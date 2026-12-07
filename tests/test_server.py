"""Server tests: login & permissions (NFR5), encryption (NFR6), audit trail (FR10, NFR8),
human-review rules (FR9, FR11–FR13) and retention (NFR9).

Run from the project folder:  python -m pytest tests -v
"""
import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp())
os.environ["NEXGUARD_USERS"] = str(TMP / "users.json")      # isolated demo accounts
os.environ["NEXGUARD_CAMERAS"] = str(TMP / "cameras.json")  # and camera list
os.environ["NEXGUARD_WHATSAPP"] = str(TMP / "whatsapp.json")
os.environ["NEXGUARD_ACCESS_RECORDS"] = str(TMP / "access_records.json")   # never the installation's badge swipes
_ROOT = Path(__file__).resolve().parent.parent
SERVER_ROOM = {"id": "server-room", "name": "Server Room", "polygon": [[0.5, 0.0], [1.0, 0.0], [1.0, 1.0], [0.5, 1.0]],
               "permitted_hours": [["08:00", "18:00"]], "requires_access_record": True, "animal_response": "Notify"}


def shipped_config() -> str:
    """The shipped example config (the installation's own config.json is not in git)."""
    cfg = json.loads((_ROOT / "config" / "config.example.json").read_text(encoding="utf-8"))
    cfg.pop("work_time_mode", None)
    cfg["work_time"] = {"enabled": False, "start": "08:00", "end": "18:00", "days": list(range(7))}
    # the user may rename or delete zones while testing: the tests always have this one
    cfg["zones"] = [SERVER_ROOM] + [z for z in cfg["zones"] if z["id"] != "server-room"]
    return json.dumps(cfg, indent=2)


(TMP / "config.json").write_text(shipped_config())
os.environ["NEXGUARD_CONFIG"] = str(TMP / "config.json")    # tests never touch the real config

from fastapi.testclient import TestClient  # noqa: E402
from nexguard.secure_store import SecureStore  # noqa: E402
from nexguard.server import create_app  # noqa: E402

JPEG = bytes.fromhex("ffd8ffe000104a46494600010100000100010000ffd9")


def event(i, rec="Escalate", recorded_at=None):
    return {"event_id": f"EVT-T-{i:03d}", "zone_id": "server-room", "zone_name": "Server Room",
            "track_id": i, "category": "human", "detected_class": "person",
            "timestamp": "2026-11-25T22:40:00", "mean_confidence": 0.9,
            "partially_visible": False, "appeared_inside": False, "recommendation": rec,
            "reason": "Entry outside permitted hours with no valid authorization.",
            "evidence": ["x"], "snapshot": "",
            "recorded_at": (recorded_at or datetime.now()).isoformat(timespec="seconds")}


@pytest.fixture(autouse=True)
def fresh_settings():
    """Every test starts from the shipped settings: nothing a test saves (zones, cameras, WhatsApp,
    floor plan) leaks into the next one, whatever order the tests run in."""
    (TMP / "config.json").write_text(shipped_config())
    for name in ("cameras.json", "whatsapp.json", "access_records.json"):
        (TMP / name).unlink(missing_ok=True)
    yield


@pytest.fixture()
def env():
    data = Path(tempfile.mkdtemp())
    store = SecureStore(data)
    e1 = event(1)
    e1["snapshot"] = store.save_snapshot(e1["event_id"], JPEG)
    store.append("events.log", e1)
    store.append("events.log", event(2, rec="Notify"))
    store.append("events.log", event(3, rec="Request Confirmation"))
    from nexguard.server import USERS_PATH, load_users
    load_users()
    users_before = USERS_PATH.read_text()
    yield TestClient(create_app(data, background=False)), store, data   # tests call the phone-alert check themselves
    USERS_PATH.write_text(users_before)                  # tests that change passwords undo it


@pytest.fixture()
def no_delay(monkeypatch):
    """Skip the 0.5 s pause after a wrong password, so lockout tests run fast."""
    import nexguard.server as server
    monkeypatch.setattr(server.time, "sleep", lambda s: None)


def login(c, user="officer1", pw="officer123"):
    r = c.post("/api/login", json={"username": user, "password": pw})
    assert r.status_code == 200
    return r


# ---------------------------------------------------------------- NFR5
def test_everything_protected_without_login(env):
    c, *_ = env
    assert c.get("/api/health").status_code == 200
    for url in ("/api/events", "/api/snapshots/EVT-T-001", "/api/audit", "/api/settings", "/api/me"):
        assert c.get(url).status_code == 401, url
    assert c.post("/api/events/EVT-T-001/decision", json={"status": "resolved", "finalDecision": "Escalate"}).status_code == 401


def test_wrong_password_rejected(env):
    c, *_ = env
    assert c.post("/api/login", json={"username": "officer1", "password": "nope"}).status_code == 401


def test_officer_cannot_read_audit_but_admin_can(env):
    c, *_ = env
    login(c)
    assert c.get("/api/audit").status_code == 403
    login(c, "admin", "admin123")
    assert c.get("/api/audit").status_code == 200


def test_full_audit_includes_events_decisions_and_settings_changes(env):
    c, *_ = env
    login(c, "admin", "admin123")
    assert c.post("/api/events/EVT-T-001/decision",
                  json={"status": "resolved", "finalDecision": "Escalate"}).status_code == 200
    assert c.put("/api/admin/settings", json={"zones": [ZONE], "retention_days": 14}).status_code == 200

    entries = c.get("/api/audit").json()
    assert {entry["type"] for entry in entries} == {"event_created", "decision", "settings_changed"}
    assert any(entry["event_id"] == "EVT-T-001" and entry["type"] == "decision"
               and entry["actor"] == "admin" for entry in entries)
    assert any(entry["type"] == "settings_changed" and entry["actor"] == "admin"
               for entry in entries)
    assert entries == sorted(entries, key=lambda entry: entry["timestamp"], reverse=True)


def test_logout_ends_session(env):
    c, *_ = env
    login(c)
    c.post("/api/logout")
    assert c.get("/api/events").status_code == 401


# ---------------------------------------------------------------- NFR6
def test_data_encrypted_on_disk(env):
    c, store, data = env
    raw_events = (data / "events.log").read_text()
    assert "Server Room" not in raw_events and "person" not in raw_events
    raw_snap = (data / "snapshots" / "EVT-T-001.jpg.enc").read_bytes()
    assert not raw_snap.startswith(b"\xff\xd8")             # not a readable JPEG
    login(c)
    r = c.get("/api/snapshots/EVT-T-001")
    assert r.status_code == 200 and r.content == JPEG       # decrypted for logged-in users


# ---------------------------------------------------------------- FR9–FR13, NFR8
def test_accept_records_reviewer_from_session(env):
    c, store, _ = env
    login(c)
    r = c.post("/api/events/EVT-T-001/decision",
               json={"status": "resolved", "finalDecision": "Escalate", "secondGuard": "Guard Amine"})
    assert r.status_code == 200
    d = store.read("decisions.log")[-1]
    assert d["reviewer"] == "officer1" and d["ai_recommendation"] == "Escalate"
    assert d["final_decision"] == "Escalate" and d["second_guard"] == "Guard Amine" and d["decided_at"]
    ev = next(e for e in c.get("/api/events").json() if e["id"] == "EVT-T-001")
    assert ev["status"] == "resolved" and ev["reviewer"] == "officer1"


def test_override_needs_reason(env):
    c, *_ = env
    login(c)
    url = "/api/events/EVT-T-002/decision"
    assert c.post(url, json={"status": "resolved", "finalDecision": "Ignore"}).status_code == 422
    assert c.post(url, json={"status": "resolved", "finalDecision": "Ignore",
                             "overrideReason": "Known maintenance staff"}).status_code == 200


def test_resolved_event_cannot_be_changed(env):
    c, *_ = env
    login(c)
    url = "/api/events/EVT-T-001/decision"
    c.post(url, json={"status": "resolved", "finalDecision": "Escalate"})
    assert c.post(url, json={"status": "resolved", "finalDecision": "Ignore",
                             "overrideReason": "x"}).status_code == 409


def test_request_confirmation_on_hold_then_resolved(env):
    c, *_ = env
    login(c)
    url = "/api/events/EVT-T-003/decision"
    assert c.post(url, json={"status": "on_hold"}).status_code == 200
    ev = next(e for e in c.get("/api/events").json() if e["id"] == "EVT-T-003")
    assert ev["status"] == "on_hold"
    assert c.post(url, json={"status": "resolved", "finalDecision": "Ignore",
                             "overrideReason": "Officer checked: cleaner"}).status_code == 200


def test_browser_events_can_be_added(env):
    c, store, _ = env
    login(c)
    body = {"id": "EVT-B-1", "zoneId": "server-room", "zoneName": "Server Room", "category": "human",
            "detectedClass": "person", "timestamp": "2026-11-25T23:00:00", "meanConfidence": 0.8,
            "partiallyVisible": False, "appearedInside": False, "recommendation": "Escalate",
            "reason": "Entry outside permitted hours.",                        # 23:00, the zone is open 08:00–18:00
            "snapshot": "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2Q=="}
    assert c.post("/api/events", json=body).status_code == 201
    assert c.post("/api/events", json=body).status_code == 409            # no duplicates
    assert c.get("/api/snapshots/EVT-B-1").status_code == 200
    saved = next(e for e in c.get("/api/events").json() if e["id"] == "EVT-B-1")
    assert saved["snapshot"] == "/api/snapshots/EVT-B-1"
    dog = {**body, "id": "EVT-B-2", "category": "animal", "detectedClass": "dog"}
    assert c.post("/api/events", json=dog).json()["reported"] is False       # animals are never reported


def test_server_decides_browser_event_response(env, monkeypatch, tmp_path):
    """The browser only reports what the camera saw; the server applies the detector's rules."""
    import nexguard.server as server
    records = tmp_path / "access_records.json"
    records.write_text(json.dumps([{"zone": "server-room", "time": "2026-11-25T09:00:05", "result": "granted",
                                    "badge": "B-1042", "valid_until": "2026-11-25T18:00:00"}]))
    monkeypatch.setattr(server, "ACCESS_RECORDS_PATH", records)
    cfg = tmp_path / "config.json"                       # the shipped zones, whatever other tests saved
    cfg.write_text(shipped_config())
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    c, *_ = env
    login(c)
    seen = {"zoneId": "server-room", "zoneName": "x", "category": "human", "detectedClass": "person",
            "meanConfidence": 0.9, "partiallyVisible": False, "appearedInside": False}
    # outside permitted hours: Escalate, even if the browser claims Ignore
    r = c.post("/api/events", json={**seen, "id": "EVT-B-10", "timestamp": "2026-11-25T23:00:00", "recommendation": "Ignore"})
    assert r.status_code == 201 and r.json()["recommendation"] == "Escalate"
    saved = next(e for e in c.get("/api/events").json() if e["id"] == "EVT-B-10")
    name = next(z["name"] for z in json.loads(cfg.read_text())["zones"] if z["id"] == "server-room")
    assert saved["recommendation"] == "Escalate" and saved["zoneName"] == name and saved["evidence"]   # the server's name
    # badge swiped just before: authorized, nothing to review, nothing stored
    r = c.post("/api/events", json={**seen, "id": "EVT-B-11", "timestamp": "2026-11-25T09:00:20"})
    assert r.status_code == 200 and r.json()["reported"] is False
    assert all(e["id"] != "EVT-B-11" for e in c.get("/api/events").json())
    # a second person on the same swipe (tailgating): reported
    r = c.post("/api/events", json={**seen, "id": "EVT-B-12", "timestamp": "2026-11-25T09:00:25"})
    assert r.status_code == 201 and r.json()["recommendation"] == "Notify"
    # first seen inside the zone (close to a webcam): an officer must confirm
    r = c.post("/api/events", json={**seen, "id": "EVT-B-13", "timestamp": "2026-11-25T23:00:00", "appearedInside": True})
    assert r.json()["recommendation"] == "Request Confirmation"


def test_admin_clears_events_to_review(env):
    c, store, data = env
    login(c)
    assert c.post("/api/admin/events/clear-review").status_code == 403          # officers can't
    c.post("/api/events/EVT-T-002/decision", json={"status": "resolved", "finalDecision": "Notify"})
    login(c, "admin", "admin123")
    assert c.post("/api/admin/events/clear-review").json() == {"deleted_events": 2}
    assert [e["id"] for e in c.get("/api/events").json()] == ["EVT-T-002"]      # the decided one stays
    assert not list((data / "snapshots").iterdir())                              # EVT-T-001's snapshot is gone
    assert any(a["type"] == "events_cleared" for a in c.get("/api/audit").json())


def test_work_time_button(env, monkeypatch, tmp_path):
    """Admins switch work-time mode; browser entries in permitted hours are then not reported."""
    import nexguard.server as server
    cfg = tmp_path / "config.json"
    cfg.write_text(shipped_config())
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    monkeypatch.setattr(server, "ACCESS_RECORDS_PATH", tmp_path / "access_records.json")
    (tmp_path / "access_records.json").write_text("[]")
    c, *_ = env
    login(c)
    assert c.get("/api/settings").json()["work_time_mode"] is False
    assert c.get("/api/settings").json()["reminder_minutes"] == 5
    assert c.put("/api/admin/work-time", json={"enabled": True}).status_code == 403   # officers can't
    zone = json.loads(cfg.read_text())["zones"][0]
    start = zone["permitted_hours"][0][0]
    seen = {"zoneId": zone["id"], "zoneName": "x", "category": "human", "detectedClass": "person",
            "meanConfidence": 0.9, "partiallyVisible": False, "appearedInside": False}
    in_hours = f"2026-11-25T{start}:30"
    r = c.post("/api/events", json={**seen, "id": "EVT-W-1", "timestamp": in_hours})
    assert r.status_code == 201 and r.json()["recommendation"] == "Notify"            # no badge: tailgating
    login(c, "admin", "admin123")
    assert c.put("/api/admin/work-time", json={"enabled": True}).json()["work_time"]["enabled"] is True
    assert c.get("/api/settings").json()["work_time_mode"] is True
    assert json.loads(cfg.read_text())["zones"] == json.loads(shipped_config())["zones"]   # zones untouched
    r = c.post("/api/events", json={**seen, "id": "EVT-W-2", "timestamp": in_hours})
    assert r.status_code == 200 and r.json()["reported"] is False and "work time" in r.json()["reason"]
    r = c.post("/api/events", json={**seen, "id": "EVT-W-3", "timestamp": "2026-11-25T23:30:00"})
    assert r.status_code == 201 and r.json()["recommendation"] == "Escalate"          # after hours: still an alert
    audit = [a for a in c.get("/api/audit").json() if a["type"] == "work_time_changed"]
    assert len(audit) == 1 and "ON" in audit[0]["summary"] and audit[0]["actor"] == "admin"
    c.put("/api/admin/work-time", json={"enabled": False})
    r = c.post("/api/events", json={**seen, "id": "EVT-W-4", "timestamp": in_hours})
    assert r.status_code == 201
    assert all(e["recordedAt"] for e in c.get("/api/events").json() if e["id"].startswith("EVT-W"))


def test_runtime_settings_include_zone_geometry_and_rules(env):
    c, *_ = env
    login(c)
    zone = c.get("/api/settings").json()["zones"][0]
    configured = json.loads(Path(os.environ["NEXGUARD_CONFIG"]).read_text())["zones"][0]
    assert zone["id"] == configured["id"]
    assert zone["polygon"] == configured["polygon"]
    assert zone["permitted_hours"] == configured["permitted_hours"]
    assert zone["requires_access_record"] == configured["requires_access_record"]
    assert zone["animal_response"] == configured["animal_response"]


# ---------------------------------------------------------------- NFR9
def test_retention_deletes_old_data(env):
    c, store, _ = env
    old = event(9, recorded_at=datetime.now() - timedelta(days=40))
    old["snapshot"] = store.save_snapshot(old["event_id"], JPEG)
    store.append("events.log", old)
    login(c, "admin", "admin123")
    r = c.post("/api/admin/retention?days=30")
    assert r.json() == {"deleted_events": 1}
    ids = [e["event_id"] for e in store.read("events.log")]
    assert "EVT-T-009" not in ids and "EVT-T-001" in ids
    assert store.load_snapshot("EVT-T-009.jpg.enc") is None


# ---------------------------------------------------------------- FR1 settings (admin only)
ZONE = {"id": "lab-door", "name": "Chemistry Lab Door",
        "polygon": [[0.1, 0.5], [0.6, 0.5], [0.6, 0.95], [0.1, 0.95]],
        "permitted_hours": [["07:30", "19:00"]], "requires_access_record": True,
        "animal_response": "Notify"}


def test_officer_cannot_view_or_change_zone_settings(env):
    c, *_ = env
    login(c)
    assert c.get("/api/admin/settings").status_code == 403
    assert c.put("/api/admin/settings", json={"zones": [ZONE], "retention_days": 30}).status_code == 403


def test_admin_changes_zones_and_change_is_audited(env):
    c, store, _ = env
    login(c, "admin", "admin123")
    r = c.put("/api/admin/settings", json={"zones": [ZONE], "retention_days": 14})
    assert r.status_code == 200
    saved = json.loads(Path(os.environ["NEXGUARD_CONFIG"]).read_text())
    assert saved["zones"][0]["name"] == "Chemistry Lab Door" and saved["retention_days"] == 14
    assert saved["confirm_frames"] == 3                       # other settings are kept
    log = store.read("settings.log")[-1]
    assert log["changed_by"] == "admin" and log["after"]["retention_days"] == 14
    assert c.get("/api/admin/settings/history").json()[0]["changed_by"] == "admin"
    door = {**ZONE, "id": "back-door", "name": "Back door", "kind": "door",
            "polygon": [[0.4, 0.2], [0.6, 0.2], [0.6, 0.8], [0.4, 0.8]]}
    assert c.put("/api/admin/settings", json={"zones": [ZONE, door], "retention_days": 14}).status_code == 200
    kinds = {z["id"]: z["kind"] for z in c.get("/api/settings").json()["zones"]}
    assert kinds == {ZONE["id"]: "area", "back-door": "door"}                 # both kinds at once


def test_change_log_is_for_admin_and_chief_only(env):
    c, *_ = env
    login(c, "admin", "admin123")
    vault = {**ZONE, "id": "vault", "name": "Vault"}
    assert c.put("/api/admin/settings", json={"zones": [ZONE, vault], "retention_days": 14}).status_code == 200
    entries = c.get("/api/changes").json()
    assert entries[0]["by"] == "admin"
    assert "Added area “Vault”: 07:30–19:00, badge required" in [d for e in entries for d in e["details"]]
    c.post("/api/logout")
    login(c, "chief1", "chief123")
    assert c.get("/api/changes").status_code == 200
    c.post("/api/logout")
    login(c)                                                                   # an officer
    assert c.get("/api/changes").status_code == 403


@pytest.mark.parametrize("bad", [
    {"polygon": [[0.1, 0.1], [0.2, 0.2]]},                     # fewer than 4 points
    {"polygon": [[0.1, 0.1], [0.8, 0.1], [0.5, 0.8]]},         # not enough corners for a doorway
    {"polygon": [[0.1, 0.1], [1.4, 0.2], [0.3, 0.9]]},         # outside the image
    {"permitted_hours": [["25:00", "18:00"]]},                 # not a time
    {"id": "Bad Id!"},
    {"animal_response": "Ignore everything"},
    {"kind": "door", "polygon": [[0.1, 0.1], [0.3, 0.1], [0.35, 0.5], [0.2, 0.9], [0.1, 0.5]]},   # a door has 4 corners
    {"kind": "window"},
])
def test_invalid_zone_settings_rejected(env, bad):
    c, *_ = env
    login(c, "admin", "admin123")
    before = Path(os.environ["NEXGUARD_CONFIG"]).read_text()
    r = c.put("/api/admin/settings", json={"zones": [{**ZONE, **bad}], "retention_days": 30})
    assert r.status_code == 422
    assert Path(os.environ["NEXGUARD_CONFIG"]).read_text() == before  # nothing written


# ---------------------------------------------------------------- NFR5 hardening
def test_account_locked_after_repeated_wrong_passwords(env, no_delay):
    c, *_ = env
    for _ in range(5):
        assert c.post("/api/login", json={"username": "officer1", "password": "guess"}).status_code == 401
    r = c.post("/api/login", json={"username": "officer1", "password": "officer123"})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0    # even the right password
    assert "Try again" in r.json()["detail"]
    login(c, "admin", "admin123")                                          # other accounts unaffected


def test_guessing_across_many_accounts_locks_the_client(env, no_delay):
    c, *_ = env
    for i in range(20):
        c.post("/api/login", json={"username": f"user{i}", "password": "guess"})
    assert c.post("/api/login", json={"username": "admin", "password": "admin123"}).status_code == 429


def test_unknown_user_and_wrong_password_look_the_same(env, no_delay):
    c, *_ = env
    a = c.post("/api/login", json={"username": "nobody", "password": "x"})
    b = c.post("/api/login", json={"username": "officer1", "password": "x"})
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_session_ends_when_account_is_changed_or_removed(env):
    from nexguard.server import USERS_PATH, set_password
    c, *_ = env
    login(c)
    set_password("officer1", "a-new-long-password")                # e.g. --add-user by an admin
    assert c.get("/api/events").status_code == 401
    login(c, "admin", "admin123")
    users = json.loads(USERS_PATH.read_text())
    users["admin"]["role"] = "officer"                             # demoted while logged in
    USERS_PATH.write_text(json.dumps(users))
    assert c.get("/api/audit").status_code == 403
    del users["admin"]
    USERS_PATH.write_text(json.dumps(users))
    assert c.get("/api/events").status_code == 401


def test_demo_password_is_flagged_and_can_be_changed(env):
    c, store, data = env
    other_device = TestClient(c.app)
    login(other_device)
    assert login(c).json()["demoPassword"] is True
    url = "/api/me/password"
    assert c.post(url, json={"currentPassword": "wrong", "newPassword": "long-enough-1"}).status_code == 403
    assert c.post(url, json={"currentPassword": "officer123", "newPassword": "short"}).status_code == 422
    assert c.post(url, json={"currentPassword": "officer123", "newPassword": "admin123"}).status_code == 422
    r = c.post(url, json={"currentPassword": "officer123", "newPassword": "long-enough-1"})
    assert r.status_code == 200 and r.json()["demoPassword"] is False
    assert c.get("/api/me").json()["demoPassword"] is False          # this session continues
    assert other_device.get("/api/events").status_code == 401        # other sessions logged out
    assert c.post("/api/login", json={"username": "officer1", "password": "officer123"}).status_code == 401
    assert login(c, "officer1", "long-enough-1").json()["demoPassword"] is False
    login(c, "admin", "admin123")
    assert any(e["type"] == "password_changed" and e["actor"] == "officer1" for e in c.get("/api/audit").json())
    assert "long-enough-1" not in (data / "accounts.log").read_text()


def test_security_headers(env):
    c, *_ = env
    for r in (c.get("/api/health"), c.get("/api/events")):
        assert r.headers["X-Content-Type-Options"] == "nosniff"
        assert r.headers["X-Frame-Options"] == "DENY"
        assert r.headers["Referrer-Policy"] == "no-referrer"
        assert r.headers["Cache-Control"] == "no-store"


BROWSER_EVENT = {"id": "EVT-20261126-221530-a3f9c1", "zoneId": "server-room", "zoneName": "Server Room",
                 "category": "human", "detectedClass": "person", "timestamp": "2026-11-25T23:00:00",
                 "meanConfidence": 0.8, "partiallyVisible": False, "appearedInside": False,
                 "recommendation": "Escalate", "reason": "Entry outside permitted hours.", "evidence": ["x"]}


@pytest.mark.parametrize("bad", [
    {"id": "../../config/users"},                                   # becomes a file name
    {"id": "a b"},
    {"timestamp": "yesterday"},
    {"meanConfidence": 3},
    {"reason": "x" * 501},
    {"evidence": ["x" * 301]},
    {"snapshot": "data:text/html;base64,PGgxPg=="},
    {"snapshot": "data:image/jpeg;base64,PGgxPg=="},                # base64, but not a JPEG
    {"snapshot": "data:image/jpeg;base64,not base64!"},
])
def test_invalid_browser_events_rejected(env, bad):
    c, _, data = env
    login(c)
    assert c.post("/api/events", json={**BROWSER_EVENT, **bad}).status_code == 422
    assert sorted(p.name for p in (data / "snapshots").iterdir()) == ["EVT-T-001.jpg.enc"]
    assert not list(data.parent.glob("*.jpg.enc")) and not (_ROOT / "config" / "users.jpg.enc").exists()


def test_oversized_snapshot_rejected(env):
    import base64
    c, *_ = env
    login(c)
    big = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8" + b"\0" * 2_100_000).decode()
    assert c.post("/api/events", json={**BROWSER_EVENT, "snapshot": big}).status_code in (413, 422)


def test_two_officers_cannot_both_resolve_the_same_event(env, monkeypatch):
    import threading
    import time
    c, *_ = env
    original = SecureStore.append

    def slow_append(self, name, record):                 # widen the race window
        if name == "decisions.log":
            time.sleep(0.3)
        original(self, name, record)

    monkeypatch.setattr(SecureStore, "append", slow_append)
    officers = [TestClient(c.app), TestClient(c.app)]
    login(officers[0])
    login(officers[1], "admin", "admin123")
    codes = []
    body = {"status": "resolved", "finalDecision": "Escalate"}
    threads = [threading.Thread(target=lambda o=o: codes.append(
        o.post("/api/events/EVT-T-001/decision", json=body).status_code)) for o in officers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [200, 409]


def test_events_from_the_detector_appear_after_dashboard_polls(env):
    c, store, _ = env                      # `store` is a separate instance, like the detector process
    login(c)
    assert len(c.get("/api/events").json()) == 3
    store.append("events.log", event(4))
    assert {e["id"] for e in c.get("/api/events").json()} >= {"EVT-T-004"}


def test_lockout_memory_does_not_grow_with_made_up_usernames():
    from nexguard.server import LOCKOUT_SECONDS, LoginLimiter
    now = [1000.0]
    lim = LoginLimiter(clock=lambda: now[0])
    for i in range(10_000):                               # refused/allowed checks store nothing
        lim.retry_after(f"made-up-{i}", "10.0.0.1")
    assert lim._fails == {}
    for _ in range(5):
        lim.failed("officer1", "10.0.0.1")
    assert lim.retry_after("officer1", "10.0.0.2") > 0     # still locked out
    now[0] += LOCKOUT_SECONDS + 61
    assert lim.retry_after("officer1", "10.0.0.1") == 0 and lim._fails == {}   # expired entries forgotten


def test_time_in_zone_second_snapshot_and_long_stay_escalation(env):
    """The camera sends how long the person stays; past stay_escalate_seconds (60) → Escalate."""
    c, store, data = env
    login(c)
    shot = "data:image/jpeg;base64," + __import__("base64").b64encode(JPEG).decode()
    assert c.post("/api/events/EVT-NOPE/stay", json={"seconds": 3, "state": "inside"}).status_code == 404
    r = c.post("/api/events/EVT-T-002/stay", json={"seconds": 2.04, "state": "inside", "snapshot": shot})
    assert r.status_code == 200 and r.json()["seconds"] == 2.0
    e = next(e for e in c.get("/api/events").json() if e["id"] == "EVT-T-002")
    assert e["staySeconds"] == 2.0 and e["stayState"] == "inside" and e["recommendation"] == "Notify"
    assert e["snapshot2"] == "/api/snapshots/EVT-T-002?n=2"
    assert c.get(e["snapshot2"]).content == JPEG
    assert c.get("/api/snapshots/EVT-T-003?n=2").status_code == 404
    # a later update keeps the second snapshot (sent once), and a long stay escalates
    c.post("/api/events/EVT-T-002/stay", json={"seconds": 75, "state": "left"})
    e = next(e for e in c.get("/api/events").json() if e["id"] == "EVT-T-002")
    assert e["recommendation"] == "Escalate" and e["stayState"] == "left" and e["snapshot2"]
    assert e["reason"].startswith("Stayed in the zone for 1 min 15 s") and "Notify" in e["reason"]
    # what the officer saw counts: accepting Escalate is not an override
    r = c.post("/api/events/EVT-T-002/decision", json={"status": "resolved", "finalDecision": "Escalate"})
    assert r.status_code == 200 and r.json()["ai_recommendation"] == "Escalate"
    # clearing the queue also deletes stays and second snapshots
    c.post("/api/events/EVT-T-003/stay", json={"seconds": 5, "state": "inside", "snapshot": shot})
    login(c, "admin", "admin123")
    c.post("/api/admin/events/clear-review")
    assert set(store.stays()) == {"EVT-T-002"}
    assert sorted(p.name for p in (data / "snapshots").iterdir()) == ["EVT-T-002.second.jpg.enc"]


class FakeWhatsApp:
    """Stands in for Meta's WhatsApp Cloud API (graph.facebook.com)."""

    def __init__(self, monkeypatch, tmp_path):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import nexguard.notify as notify
        self.got = got = []

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, code, out):
                self.send_response(code); self.end_headers(); self.wfile.write(json.dumps(out).encode())

            def do_GET(self):
                if self.headers["Authorization"] != "Bearer " + "T" * 30:
                    return self._reply(401, {"error": {"code": 190, "message": "Invalid OAuth access token"}})
                if not self.path.startswith("/1234567890?"):
                    return self._reply(400, {"error": {"code": 100, "message": "Unsupported get request"}})
                self._reply(200, {"verified_name": "NexGuard Security", "display_phone_number": "+1 555 0100"})

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"] or 0))
                got.append((self.path, body))
                if self.path.endswith("/media"):
                    return self._reply(200, {"id": "MEDIA-1"})
                if b'"to": "15550000000"' in body:      # a number not on the allowed list
                    return self._reply(400, {"error": {"code": 131030, "message": "Recipient not in allowed list"}})
                self._reply(200, {"messages": [{"id": "wamid.1"}]})

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        monkeypatch.setattr(notify, "API", f"http://127.0.0.1:{self.srv.server_port}")
        monkeypatch.setattr(notify, "WHATSAPP_PATH", tmp_path / "whatsapp.json")
        self.path = tmp_path / "whatsapp.json"

    def messages(self):
        return [json.loads(b) for p, b in self.got if p.endswith("/messages")]

    def wait(self, n):
        deadline = datetime.now().timestamp() + 5
        while len(self.got) < n and datetime.now().timestamp() < deadline:   # sent in the background
            __import__("time").sleep(0.05)


def test_whatsapp_phone_alerts(env, monkeypatch, tmp_path):
    """New events, long-stay escalations and reminders are sent once each (fake WhatsApp)."""
    import nexguard.notify as notify
    wa = FakeWhatsApp(monkeypatch, tmp_path)
    assert notify.load_settings() is None and notify.send("x") is False       # not set up: nothing sent
    wa.path.write_text(json.dumps({"access_token": "T" * 30, "phone_number_id": "1234567890",
                                   "recipients": ["212612345678"], "business": "NexGuard Security"}))
    c, store, _ = env
    login(c)
    assert c.get("/api/settings").json()["whatsapp"] == {"configured": True, "business": "NexGuard Security", "phones": 1}
    alerts = c.app.state.phone_alerts
    assert alerts.check() == []                                  # events already there: no flood
    e = event(4, rec="Notify")
    e["snapshot"] = store.save_snapshot(e["event_id"], JPEG)
    e["camera"] = "Server room door"
    store.append("events.log", e)
    assert alerts.check() == [("new", "EVT-T-004")]
    assert alerts.check() == []
    store.record_stay("EVT-T-004", 61, "inside")
    assert alerts.check() == [("escalated", "EVT-T-004")]
    later = datetime.now().timestamp() + 5 * 60 + 1
    due = alerts.check(now=later)                                # every event still waiting after 5 min
    assert sorted(due) == [("reminder", f"EVT-T-00{i}") for i in range(1, 5)]
    assert ("reminder", "EVT-T-004") not in alerts.check(now=later + 60)    # again only after 5 more min
    wa.wait(7)                                                   # picture upload + 6 messages
    assert len(wa.got) == 7
    assert wa.got[0][0] == "/1234567890/media" and b"image/jpeg" in wa.got[0][1] and JPEG in wa.got[0][1]
    msgs = wa.messages()
    assert msgs[0]["type"] == "image" and msgs[0]["image"]["id"] == "MEDIA-1" and msgs[0]["to"] == "212612345678"
    assert "Server room door" in msgs[0]["image"]["caption"]
    assert all(m["type"] == "text" for m in msgs[1:])
    assert any("Escalate" in m["text"]["body"] for m in msgs[1:])
    wa.srv.shutdown()


def test_whatsapp_template_for_phones_that_did_not_write(monkeypatch, tmp_path):
    """With a message template, alerts are sent with it (one line), then the picture."""
    import nexguard.notify as notify
    wa = FakeWhatsApp(monkeypatch, tmp_path)
    s = {"access_token": "T" * 30, "phone_number_id": "1234567890", "recipients": ["212612345678"],
         "send_snapshot": True, "template": "nexguard_alert", "template_language": "fr"}
    assert notify.send_all("🚨 Escalate\nPerson in Server Room", JPEG, s)[0]["ok"]
    m = wa.messages()
    assert m[0]["type"] == "template" and m[0]["template"]["language"] == {"code": "fr"}
    assert m[0]["template"]["components"][0]["parameters"][0]["text"] == "🚨 Escalate · Person in Server Room"
    assert m[1]["type"] == "image"
    wa.srv.shutdown()


def test_chief_of_security_switches_work_time_officers_cannot(env, monkeypatch, tmp_path):
    import nexguard.server as server
    cfg = tmp_path / "config.json"
    cfg.write_text(shipped_config())
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    c, *_ = env
    login(c)
    assert c.put("/api/admin/work-time", json={"enabled": True}).status_code == 403
    assert login(c, "chief1", "chief123").json()["role"] == "chief"
    assert c.put("/api/admin/work-time", json={"enabled": True}).json()["work_time"]["enabled"] is True
    changed = c.get("/api/settings").json()["work_time_changed"]
    assert changed["by"] == "chief1"
    assert c.get("/api/admin/settings").status_code == 403          # zones stay admin-only
    c.put("/api/admin/work-time", json={"enabled": False})


def test_alert_timings_are_set_in_settings(env, monkeypatch, tmp_path):
    import nexguard.server as server
    cfg = tmp_path / "config.json"
    cfg.write_text(shipped_config())
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    c, *_ = env
    login(c, "admin", "admin123")
    s = c.get("/api/admin/settings").json()
    assert s["stay_escalate_seconds"] == 60 and s["second_snapshot_seconds"] == 2 and s["reminder_minutes"] == 5
    r = c.put("/api/admin/settings", json={"zones": s["zones"], "retention_days": 30, "stay_escalate_seconds": 90,
                                           "second_snapshot_seconds": 3, "reminder_minutes": 10})
    assert r.status_code == 200
    saved = json.loads(cfg.read_text())
    assert (saved["stay_escalate_seconds"], saved["second_snapshot_seconds"], saved["reminder_minutes"]) == (90, 3, 10)
    assert c.get("/api/settings").json()["stay_escalate_seconds"] == 90
    assert c.put("/api/admin/settings", json={"zones": s["zones"], "retention_days": 30,
                                              "second_snapshot_seconds": 0}).status_code == 422


def test_cameras_added_managed_and_watched_together_by_high_ranks(env):
    """Several cameras, each with its own detector (a stand-in here), started and stopped by the
    admin or the chief of security; officers only see them. Passwords are never shown."""
    import sys
    import time as _t
    c, *_ = env
    cams = c.app.state.cameras
    fake = ("import signal, sys, time\n"
            "signal.signal(signal.SIGINT, lambda *a: sys.exit(0))\n"
            "print('NexGuard detector: LIVE source', flush=True)\n"
            "print('[ALERT] EVT-1 -> Escalate', flush=True)\n"
            "time.sleep(30)\n")
    commands = []
    cams.command = lambda cam: commands.append(cam) or [sys.executable, "-c", fake]
    login(c)
    r = c.get("/api/cameras").json()
    assert r["canControl"] is False and [x["name"] for x in r["cameras"]] == ["Built-in camera"]
    assert "address" not in r["cameras"][0]
    assert c.post("/api/cameras", json={"name": "Door", "kind": "local"}).status_code == 403
    assert c.post("/api/cameras/cam-builtin/start").status_code == 403
    login(c, "chief1", "chief123")
    zone = c.get("/api/settings").json()["zones"][0]["id"]
    for bad in ["--help", "0; rm -rf /", "file.mp4", "ftp://cam"]:
        assert c.post("/api/cameras", json={"name": "X", "kind": "network", "address": bad}).status_code == 422
    assert c.post("/api/cameras", json={"name": "built-in CAMERA", "kind": "local", "index": 1}).status_code == 422
    r = c.post("/api/cameras", json={"name": "Server room door", "location": "Floor 1", "kind": "network",
                                     "address": "rtsp://admin:secret@10.0.0.5:554/stream", "zones": [zone, "nope"],
                                     "show": False})
    assert r.status_code == 201
    door = r.json()
    assert door["label"] == "network camera 10.0.0.5:554" and door["zones"] == [zone]
    assert door["address"] == "rtsp://admin:•••@10.0.0.5:554/stream" and "secret" not in json.dumps(door)
    # both cameras watched at the same time
    assert c.post(f"/api/cameras/{door['id']}/start").json()["running"]
    assert c.post("/api/cameras/cam-builtin/start").json()["running"]
    assert c.post(f"/api/cameras/{door['id']}/start").status_code == 409            # already watched
    same = c.post("/api/cameras", json={"name": "Copy", "kind": "local", "index": 0}).json()
    r = c.post(f"/api/cameras/{same['id']}/start")
    assert r.status_code == 409 and "Built-in camera" in r.json()["detail"]          # one camera, one detector
    deadline = _t.time() + 5
    while _t.time() < deadline and not all(x.get("events") for x in c.get("/api/cameras").json()["cameras"][:2]):
        _t.sleep(0.05)
    listed = {x["name"]: x for x in c.get("/api/cameras").json()["cameras"]}
    assert listed["Server room door"]["state"] == "running" and listed["Server room door"]["events"] == 1
    assert listed["Built-in camera"]["state"] == "running" and listed["Built-in camera"]["started_by"] == "chief1"
    # editing keeps the saved address (and password) when it is left out, and restarts the camera
    r = c.put(f"/api/cameras/{door['id']}", json={"name": "Server door", "kind": "network",
                                                  "address": door["address"], "zones": [], "show": False})
    assert r.status_code == 200 and r.json()["running"] and r.json()["name"] == "Server door"
    assert commands[-1]["source"] == "rtsp://admin:secret@10.0.0.5:554/stream" and commands[-1]["name"] == "Server door"
    assert json.loads(cams.path.read_text())[1]["watching"] is True                  # watched again after a restart
    st = c.post(f"/api/cameras/{door['id']}/stop").json()
    assert not st["running"] and st["state"] == "stopped" and st["stopped_by"] == "chief1"
    assert c.delete("/api/cameras/cam-builtin").json() == {"removed": "cam-builtin"}  # also stops it
    assert not any(p.running() for p in cams.procs.values())
    login(c, "admin", "admin123")
    kinds = [a["type"] for a in c.get("/api/audit").json()]
    for k in ["camera_added", "camera_changed", "camera_started", "camera_stopped", "camera_removed"]:
        assert k in kinds
    # a detector that fails gives a plain reason, not program output
    cams.command = lambda cam: [sys.executable, "-c", "import sys; print('Could not read a frame'); sys.exit(1)"]
    c.post(f"/api/cameras/{door['id']}/start")
    deadline = _t.time() + 5
    while c.get("/api/cameras").json()["cameras"][0]["running"] and _t.time() < deadline:
        _t.sleep(0.05)
    st = c.get("/api/cameras").json()["cameras"][0]
    assert st["state"] == "failed" and st["message"].startswith("The camera could not be opened")
    cams.path.unlink()


def test_camera_command_names_the_camera_and_its_zones(env):
    c, *_ = env
    cmd = c.app.state.cameras.command({"id": "cam-1", "name": "Gate", "source": "1", "zones": ["a", "b"], "show": False})
    assert cmd[cmd.index("--camera-name") + 1] == "Gate" and cmd[cmd.index("--zones") + 1] == "a,b"
    assert cmd[cmd.index("--source") + 1] == "1" and "--show" not in cmd


def test_admin_connects_whatsapp_from_settings(env, monkeypatch, tmp_path):
    wa = FakeWhatsApp(monkeypatch, tmp_path)
    c, *_ = env
    ok = {"phone_number_id": "1234567890", "access_token": "T" * 30, "recipients": ["+212 612-345-678"]}
    login(c, "chief1", "chief123")
    assert c.put("/api/admin/whatsapp", json=ok).status_code == 403                  # admin only
    login(c, "admin", "admin123")
    assert c.put("/api/admin/whatsapp", json={**ok, "recipients": ["12"]}).status_code == 422
    assert c.put("/api/admin/whatsapp", json={**ok, "access_token": "bad token!"}).status_code == 422
    r = c.put("/api/admin/whatsapp", json={**ok, "access_token": "W" * 30})          # Meta refuses it
    assert r.status_code == 422 and "access token" in r.json()["detail"]
    r = c.put("/api/admin/whatsapp", json={**ok, "phone_number_id": "999999"})
    assert r.status_code == 422 and "Phone number ID" in r.json()["detail"]
    r = c.put("/api/admin/whatsapp", json={**ok, "recipients": ["+212 612 345 678", "+1 555 000 0000"]})
    d = r.json()
    assert r.status_code == 200 and d["configured"] and d["business"] == "NexGuard Security (+1 555 0100)"
    assert d["recipients"] == ["+212612345678", "+15550000000"]
    assert d["results"][0] == {"to": "+212612345678", "ok": True, "error": None}
    assert not d["results"][1]["ok"] and "allowed" in d["results"][1]["error"]
    saved = json.loads(wa.path.read_text())
    assert saved["recipients"] == ["212612345678", "15550000000"] and saved["access_token"] == "T" * 30
    # change the phones only: the token is kept
    r = c.put("/api/admin/whatsapp", json={"recipients": ["+212612345678"]})
    assert r.status_code == 200 and json.loads(wa.path.read_text())["access_token"] == "T" * 30
    assert c.post("/api/admin/whatsapp/test").json()["results"][0]["ok"]
    login(c)                                                    # officers: no phone numbers, no token
    assert c.get("/api/settings").json()["whatsapp"] == {"configured": True, "business": "NexGuard Security (+1 555 0100)", "phones": 1}
    login(c, "admin", "admin123")
    assert c.delete("/api/admin/whatsapp").json() == {"configured": False}
    assert not wa.path.exists()
    wa.srv.shutdown()


def test_work_time_schedule_and_switch(env, monkeypatch, tmp_path):
    """Work time has its own hours; it can be switched off at any moment, also inside them."""
    import nexguard.server as server
    cfg = tmp_path / "config.json"
    cfg.write_text(shipped_config())
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    monkeypatch.setattr(server, "ACCESS_RECORDS_PATH", tmp_path / "access_records.json")
    (tmp_path / "access_records.json").write_text("[]")
    c, *_ = env
    login(c, "chief1", "chief123")
    r = c.put("/api/admin/work-time", json={"enabled": True, "start": "09:00", "end": "12:00", "days": [0, 1, 2, 3, 4]})
    wt = r.json()["work_time"]
    assert (wt["start"], wt["end"], wt["days"], wt["enabled"]) == ("09:00", "12:00", [0, 1, 2, 3, 4], True)
    assert "work_time_mode" not in json.loads(cfg.read_text())                 # the new format replaces it
    assert c.put("/api/admin/work-time", json={"enabled": True, "start": "9h"}).status_code == 422
    assert c.put("/api/admin/work-time", json={"enabled": True, "days": [7]}).status_code == 422
    zone = json.loads(cfg.read_text())["zones"][0]
    seen = {"zoneId": zone["id"], "zoneName": "x", "category": "human", "detectedClass": "person",
            "meanConfidence": 0.9, "partiallyVisible": False, "appearedInside": False}
    # Wednesday 25 Nov 2026: 10:00 is work time, 14:00 is not (zone open 08:00-18:00, no badge)
    r = c.post("/api/events", json={**seen, "id": "EVT-S-1", "timestamp": "2026-11-25T10:00:00"})
    assert r.json()["reported"] is False and "work time (09:00–12:00)" in r.json()["reason"]
    assert c.post("/api/events", json={**seen, "id": "EVT-S-2", "timestamp": "2026-11-25T14:00:00"}).status_code == 201
    # Saturday: not a work day
    assert c.post("/api/events", json={**seen, "id": "EVT-S-3", "timestamp": "2026-11-28T10:00:00"}).status_code == 201
    # switched off during work time: reported again, the schedule is kept
    wt = c.put("/api/admin/work-time", json={"enabled": False}).json()["work_time"]
    assert wt["enabled"] is False and wt["start"] == "09:00"
    assert c.post("/api/events", json={**seen, "id": "EVT-S-4", "timestamp": "2026-11-25T10:00:00"}).status_code == 201


def test_video_wall_pictures_are_encrypted_and_only_made_while_watched(env):
    """Live Detection shows each camera's latest picture: written by its detector only while
    someone looks at it, encrypted on disk, and removed when the camera stops."""
    c, store, data = env
    cams = c.app.state.cameras
    assert c.get("/api/cameras/cam-builtin/frame").status_code == 401            # login needed
    login(c)
    assert not store.live_wanted("cam-builtin")
    r = c.get("/api/cameras/cam-builtin/frame")
    assert r.status_code == 204 and store.live_wanted("cam-builtin")           # nothing yet; now wanted
    store.save_live("cam-builtin", JPEG)                                        # what the detector does
    assert JPEG not in (data / "live" / "cam-builtin.jpg.enc").read_bytes()      # encrypted
    r = c.get("/api/cameras/cam-builtin/frame")
    assert r.status_code == 200 and r.content == JPEG and r.headers["content-type"] == "image/jpeg"
    t = r.headers["X-Frame-Time"]
    assert c.get(f"/api/cameras/cam-builtin/frame?since={t}").status_code == 204   # nothing newer
    assert c.get("/api/cameras/nope/frame").status_code == 404
    login(c, "chief1", "chief123")
    c.post("/api/cameras/cam-builtin/stop")
    assert not (data / "live" / "cam-builtin.jpg.enc").exists()
    cams.path.unlink(missing_ok=True)


def test_no_alert_during_work_time_even_after_the_zone_hours(env, monkeypatch, tmp_path):
    """The user's case: work time 08:00-23:00 is ON, the zone is open 08:00-18:00, someone walks
    in at 19:18 on a Monday: staff at work, no alert. A zone kept watched during work time alerts."""
    import nexguard.server as server
    cfg = tmp_path / "config.json"
    shipped = json.loads(shipped_config())
    shipped["work_time"] = {"enabled": True, "start": "08:00", "end": "23:00", "days": [0, 1, 2, 3, 4]}
    shipped["zones"] = [SERVER_ROOM, {**SERVER_ROOM, "id": "vault-door", "name": "Vault door", "kind": "door",
                                      "work_time_allowed": False}]
    cfg.write_text(json.dumps(shipped))
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    monkeypatch.setattr(server, "ACCESS_RECORDS_PATH", tmp_path / "access_records.json")
    (tmp_path / "access_records.json").write_text("[]")
    c, *_ = env
    login(c)
    seen = {"zoneName": "x", "category": "human", "detectedClass": "person", "meanConfidence": 0.9,
            "partiallyVisible": False, "appearedInside": False, "timestamp": "2026-11-30T19:18:00"}
    r = c.post("/api/events", json={**seen, "id": "EVT-WT-1", "zoneId": "server-room"})
    assert r.status_code == 200 and r.json()["reported"] is False and "work time" in r.json()["reason"]
    r = c.post("/api/events", json={**seen, "id": "EVT-WT-2", "zoneId": "vault-door"})
    assert r.status_code == 201 and r.json()["recommendation"] == "Escalate"
    assert [z["work_time_allowed"] for z in c.get("/api/settings").json()["zones"]] == [True, False]


def test_event_clips_are_stored_encrypted_played_and_deleted_with_the_event(env):
    from nexguard.clips import pack
    c, store, data = env
    login(c)
    clip = pack([(-0.5, JPEG), (0.0, JPEG), (0.5, JPEG)], 1)
    assert c.post("/api/events/EVT-T-002/clip", content=b"not a clip").status_code == 422
    assert c.post("/api/events/EVT-NOPE/clip", content=clip).status_code == 404
    assert c.post("/api/events/EVT-T-002/clip", content=clip).status_code == 201
    assert c.post("/api/events/EVT-T-002/clip", content=clip).status_code == 409        # once
    assert clip not in (data / "snapshots" / "EVT-T-002.clip.enc").read_bytes()          # encrypted
    ev = next(e for e in c.get("/api/events").json() if e["id"] == "EVT-T-002")
    assert ev["clip"] == "/api/clips/EVT-T-002"
    assert c.get(ev["clip"]).content == clip
    assert c.get("/api/clips/EVT-T-001").status_code == 404
    login(c, "admin", "admin123")
    c.post("/api/admin/events/clear-review")
    assert not (data / "snapshots" / "EVT-T-002.clip.enc").exists()


def test_clip_downloads_as_a_video(env):
    import cv2
    import numpy as np
    from nexguard.clips import pack
    c, store, _ = env
    login(c)
    frames = [cv2.imencode(".jpg", np.full((120, 160, 3), i * 20, np.uint8))[1].tobytes() for i in range(8)]
    store.save_clip("EVT-T-003", pack([(i / 8 - 0.5, f) for i, f in enumerate(frames)], 4))
    r = c.get("/api/clips/EVT-T-003?format=mp4")
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4" and len(r.content) > 500
    assert "attachment" in r.headers["content-disposition"]


def test_daily_report_page_whatsapp_and_schedule(env, monkeypatch, tmp_path):
    import nexguard.server as server
    cfg = tmp_path / "config.json"
    cfg.write_text(shipped_config())
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    wa = FakeWhatsApp(monkeypatch, tmp_path)
    c, store, _ = env
    login(c)
    assert c.get("/api/reports/daily").status_code == 403                    # chief and admin
    login(c, "chief1", "chief123")
    c.post("/api/events/EVT-T-001/decision", json={"status": "resolved", "finalDecision": "Escalate"})
    store.append("maintenance.log", {"type": "camera_problem", "username": "NexGuard", "camera": "Gate",
                                     "message": "The camera could not be opened.", "changed_at": "2026-11-25T23:10:00"})
    r = c.get("/api/reports/daily?day=2026-11-25").json()
    assert r["total"] == 3 and r["by_recommendation"]["Escalate"] == 1 and r["resolved"] == 1 and r["waiting"] == 2
    assert r["escalations"][0]["decision"] == "Escalate" and r["cameras"][0]["what"] == "problem"
    assert r["schedule"] == {"enabled": False, "time": "07:00"} and r["whatsapp"] is False
    page = c.get("/api/reports/daily/page?day=2026-11-25")
    assert page.status_code == 200 and "Daily report" in page.text and "Print / Save as PDF" in page.text
    assert c.get("/api/reports/daily?day=yesterday").status_code == 422
    assert c.post("/api/reports/daily/send?day=2026-11-25").status_code == 409      # WhatsApp not connected
    wa.path.write_text(json.dumps({"access_token": "T" * 30, "phone_number_id": "1234567890", "recipients": ["212612345678"]}))
    assert c.post("/api/reports/daily/send?day=2026-11-25").json()["results"][0]["ok"]
    body = wa.messages()[-1]["text"]["body"]
    assert "NexGuard daily report · 25/11/2026" in body and "3 entries" in body and "Gate" in body
    # every day at 07:00: yesterday's report, once
    assert c.put("/api/reports/schedule", json={"enabled": True, "time": "07:00"}).json() == {"enabled": True, "time": "07:00"}
    due = c.app.state.report_due
    assert due(datetime(2026, 11, 26, 6, 59)) is None
    assert str(due(datetime(2026, 11, 26, 7, 0))) == "2026-11-25"
    store.append("maintenance.log", {"type": "daily_report_sent", "username": "NexGuard", "day": "2026-11-25",
                                     "changed_at": "2026-11-26T07:00:00"})
    assert due(datetime(2026, 11, 26, 9, 0)) is None
    wa.srv.shutdown()


def test_floor_plan_picture_and_markers(env, monkeypatch, tmp_path):
    import nexguard.server as server
    cfg = tmp_path / "config.json"
    cfg.write_text(shipped_config())
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    c, store, data = env
    login(c)
    assert c.get("/api/floorplan").json() == {"markers": [], "image": False, "canEdit": False}
    assert c.put("/api/floorplan/image", content=JPEG).status_code == 403
    login(c, "chief1", "chief123")
    assert c.put("/api/floorplan/image", content=b"<svg/>").status_code == 422
    assert c.put("/api/floorplan/image", content=JPEG).json() == {"image": True}
    assert JPEG not in (data / "floorplan.img.enc").read_bytes()
    r = c.get("/api/floorplan/image")
    assert r.content == JPEG and r.headers["content-type"] == "image/jpeg"
    markers = [{"kind": "camera", "id": "cam-builtin", "x": 0.2, "y": 0.3}, {"kind": "zone", "id": "server-room", "x": 0.6, "y": 0.5}]
    assert c.put("/api/floorplan", json={"markers": markers}).json()["markers"] == markers
    assert c.put("/api/floorplan", json={"markers": [{**markers[0], "x": 1.5}]}).status_code == 422
    login(c)
    assert c.get("/api/floorplan").json()["markers"] == markers


def test_camera_problems_are_logged_once(env):
    import sys
    import time as _t
    c, store, _ = env
    cams = c.app.state.cameras
    cams.command = lambda cam: [sys.executable, "-c", "import sys; print('Could not read a frame'); sys.exit(1)"]
    login(c, "chief1", "chief123")
    c.post("/api/cameras/cam-builtin/start")
    deadline = _t.time() + 5
    while cams.procs["cam-builtin"].running() and _t.time() < deadline:
        _t.sleep(0.05)
    c.app.state.check_cameras()
    c.app.state.check_cameras()
    problems = [m for m in store.read("maintenance.log") if m.get("type") == "camera_problem"]
    assert len(problems) == 1 and problems[0]["camera"] == "Built-in camera" and "could not be opened" in problems[0]["message"]
    cams.path.unlink(missing_ok=True)


def test_second_camera_of_this_computer_for_an_iphone(env):
    """An iPhone used as a camera of the Mac (Continuity Camera) is camera 2: not mirrored, unlike
    the built-in camera, unless asked. Phone camera apps on the network are direct streams."""
    from nexguard.sources import resolve_source
    c, *_ = env
    cams = c.app.state.cameras
    login(c, "chief1", "chief123")
    phone = c.post("/api/cameras", json={"name": "iPhone", "kind": "local", "index": 1}).json()
    assert phone["label"] == "camera 2 of this computer (USB or iPhone)" and phone["mirror"] is False
    cmd = cams.command(cams.get(phone["id"]))
    assert cmd[cmd.index("--source") + 1] == "1" and cmd[cmd.index("--mirror") + 1] == "off"
    builtin = cams.command(cams.get("cam-builtin"))
    assert builtin[builtin.index("--mirror") + 1] == "on"
    selfie = c.post("/api/cameras", json={"name": "Front", "kind": "local", "index": 2, "mirror": True}).json()
    assert selfie["mirror"] is True
    app = resolve_source("http://192.168.1.23:4747/video", page_resolver=lambda u, h: (_ for _ in ()).throw(AssertionError("not a page")))
    assert app.live and app.target == "http://192.168.1.23:4747/video"
    cams.path.unlink(missing_ok=True)


def test_https_whenever_other_devices_can_reach_the_dashboard(tmp_path):
    from cryptography import x509
    from nexguard.server import ensure_cert, listeners
    assert listeners("127.0.0.1", None, False, False, False) == [{"host": "127.0.0.1", "port": 8888, "tls": False}]
    assert listeners("0.0.0.0", None, False, False, False) == [{"host": "0.0.0.0", "port": 8443, "tls": True}]
    assert listeners("0.0.0.0", None, False, False, True)[0]["tls"] is False           # only when forced
    assert listeners("127.0.0.1", None, False, True, False) == [{"host": "127.0.0.1", "port": 8888, "tls": False},
                                                                  {"host": "0.0.0.0", "port": 8443, "tls": True}]
    key, cert = ensure_cert(tmp_path, ["192.168.1.40"])
    c = x509.load_pem_x509_certificate(Path(cert).read_bytes())
    ips = {str(i) for i in c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress)}
    assert {"127.0.0.1", "192.168.1.40"} <= ips
    assert oct(Path(key).stat().st_mode & 0o777) == "0o600"
    first = Path(cert).read_bytes()
    assert ensure_cert(tmp_path, ["192.168.1.40"]) and Path(cert).read_bytes() == first     # kept
    ensure_cert(tmp_path, ["10.0.0.7"])                                                  # another network: new one
    assert Path(cert).read_bytes() != first


def test_secure_cookie_and_hsts_over_https(env):
    c, *_ = env
    https = TestClient(c.app, base_url="https://testserver")
    r = https.post("/api/login", json={"username": "officer1", "password": "officer123"})
    assert "secure" in r.headers["set-cookie"].lower()
    assert r.headers["strict-transport-security"] == "max-age=31536000"
    r = c.post("/api/login", json={"username": "officer1", "password": "officer123"})       # this computer, HTTP
    assert "secure" not in r.headers["set-cookie"].lower() and "strict-transport-security" not in r.headers


def test_browser_camera_automatic_doors(env, monkeypatch, tmp_path):
    """The browser sends a picture, the server finds the doors; events through them say in or out."""
    import nexguard.server as server
    cfg = tmp_path / "config.json"
    cfg.write_text(shipped_config())
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    monkeypatch.setattr(server, "ACCESS_RECORDS_PATH", tmp_path / "none.json")
    c, store, _ = env
    door = {"box": [0.4, 0.2, 0.6, 0.8], "polygon": [[0.4, 0.2], [0.6, 0.2], [0.6, 0.8], [0.4, 0.8]], "label": "door", "confidence": 0.3}
    c.app.state.door_finder.find = lambda frame: [door]
    import cv2
    import numpy as np
    picture = cv2.imencode(".jpg", np.zeros((120, 160, 3), np.uint8))[1].tobytes()
    assert c.post("/api/doors/find", content=picture).status_code == 401
    login(c)
    assert c.post("/api/doors/find", content=b"not a picture").status_code == 422
    r = c.post("/api/doors/find", content=picture).json()
    assert r["doors"] == [door] and r["settings"]["enabled"] is True
    seen = {"zoneId": "auto-door-1", "zoneName": "Door 1 (auto)", "category": "human", "detectedClass": "person",
            "meanConfidence": 0.9, "partiallyVisible": False, "appearedInside": False, "timestamp": "2026-12-04T22:30:00"}
    r = c.post("/api/events", json={**seen, "id": "EVT-D-1", "direction": "in"})
    assert r.status_code == 201 and r.json()["reason"].startswith("Going IN through Door 1 (auto).")
    assert r.json()["recommendation"] == "Request Confirmation"                       # no access records here
    ev = next(e for e in c.get("/api/events").json() if e["id"] == "EVT-D-1")
    assert ev["direction"] == "in" and ev["zoneName"] == "Door 1 (auto)"
    assert c.put("/api/admin/auto-doors", json={"enabled": True}).status_code == 403       # admin only
    login(c, "admin", "admin123")
    r = c.put("/api/admin/auto-doors", json={"enabled": True, "camera_side": "inside", "report": "in", "permitted_hours": [["00:00", "23:59"]],
                                            "requires_access_record": False})
    assert r.status_code == 200 and r.json()["camera_side"] == "inside"
    assert c.get("/api/settings").json()["auto_doors"]["report"] == "in"
    r = c.post("/api/events", json={**seen, "id": "EVT-D-2", "direction": "out"})        # open all day, no badge needed
    assert r.status_code == 200 and r.json()["reported"] is False


# ---------------------------------------------------------------- my profile
def _jpeg_with_location(w=1200, h=800) -> bytes:
    import cv2
    import numpy as np
    img = np.full((h, w, 3), 90, np.uint8)
    cv2.circle(img, (w // 2, h // 3), 120, (200, 180, 160), -1)
    jpeg = cv2.imencode(".jpg", img)[1].tobytes()
    exif = b"Exif\x00\x00" + b"GPS 33.5N 7.6W secret place"
    return jpeg[:2] + b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif + jpeg[2:]


def test_profile_is_saved_encrypted_and_checked(env):
    c, store, data = env
    login(c)
    assert c.get("/api/me/profile").json()["full_name"] == ""
    body = {"full_name": "  Sara Benali ", "staff_id": "SEC-0042", "badge_number": "B-1042",
            "job_title": "Night officer", "phone": "+212 600 00 00 00", "email": "sara@campus.example"}
    p = c.put("/api/me/profile", json=body).json()
    assert p["full_name"] == "Sara Benali" and p["staff_id"] == "SEC-0042" and p["role"] == "officer"
    assert c.get("/api/me").json()["fullName"] == "Sara Benali"
    files = list((data / "profiles").iterdir())
    assert files and all("officer1" not in f.name for f in files)              # no names in file names
    assert all(b"Sara" not in f.read_bytes() for f in files)                    # encrypted
    for bad in ({"email": "not-an-email"}, {"phone": "call me"}, {"full_name": "x" * 81}):
        assert c.put("/api/me/profile", json={**body, **bad}).status_code == 422
    change = store.read("accounts.log")[-1]
    assert change["type"] == "profile_changed" and "staff ID" in change["fields"]
    assert "SEC-0042" not in str(store.read("accounts.log"))                   # field names, never values


def test_profile_photo_is_cleaned_and_shared_with_staff_only(env):
    import cv2
    import numpy as np
    c, *_ = env
    login(c)
    assert c.put("/api/me/photo", content=b"not a picture").status_code == 422
    r = c.put("/api/me/photo", content=_jpeg_with_location(), headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 200 and r.json()["has_photo"] and c.get("/api/me").json()["hasPhoto"]
    jpeg = c.get("/api/profiles/officer1/photo").content
    assert b"GPS" not in jpeg and b"Exif" not in jpeg                          # hidden details removed
    assert cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR).shape[:2] == (400, 400)
    assert c.get("/api/profiles/nobody/photo").status_code == 404
    assert c.get("/api/team").status_code == 403                                # officers: no staff list
    c.post("/api/logout")
    assert c.get("/api/profiles/officer1/photo").status_code == 401             # logged-in staff only
    login(c, "chief1", "chief123")
    assert c.get("/api/profiles/officer1/photo").status_code == 200
    team = {p["username"]: p for p in c.get("/api/team").json()}
    assert team["officer1"]["has_photo"] and "password" not in str(team)
    c.post("/api/logout")
    login(c)
    assert not c.delete("/api/me/photo").json()["has_photo"]
    assert c.get("/api/profiles/officer1/photo").status_code == 404
