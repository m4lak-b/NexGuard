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
_ROOT = Path(__file__).resolve().parent.parent
(TMP / "config.json").write_text((_ROOT / "config" / "config.json").read_text(encoding="utf-8"))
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
    yield TestClient(create_app(data)), store, data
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
    body = {"id": "EVT-B-1", "zoneId": "server-room", "zoneName": "Server Room", "category": "animal",
            "detectedClass": "dog", "timestamp": "2026-11-25T23:00:00", "meanConfidence": 0.8,
            "partiallyVisible": False, "appearedInside": False, "recommendation": "Notify",
            "reason": "An animal (dog) entered the zone; no access authorization applies.",
            "snapshot": "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2Q=="}
    assert c.post("/api/events", json=body).status_code == 201
    assert c.post("/api/events", json=body).status_code == 409            # no duplicates
    assert c.get("/api/snapshots/EVT-B-1").status_code == 200
    saved = next(e for e in c.get("/api/events").json() if e["id"] == "EVT-B-1")
    assert saved["snapshot"] == "/api/snapshots/EVT-B-1"


def test_server_decides_browser_event_response(env, monkeypatch, tmp_path):
    """The browser only reports what the camera saw; the server applies the detector's rules."""
    import nexguard.server as server
    records = tmp_path / "access_records.json"
    records.write_text(json.dumps([{"zone": "server-room", "time": "2026-11-25T09:00:05", "result": "granted",
                                    "badge": "B-1042", "valid_until": "2026-11-25T18:00:00"}]))
    monkeypatch.setattr(server, "ACCESS_RECORDS_PATH", records)
    cfg = tmp_path / "config.json"                       # the shipped zones, whatever other tests saved
    cfg.write_text((_ROOT / "config" / "config.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    c, *_ = env
    login(c)
    seen = {"zoneId": "server-room", "zoneName": "x", "category": "human", "detectedClass": "person",
            "meanConfidence": 0.9, "partiallyVisible": False, "appearedInside": False}
    # outside permitted hours: Escalate, even if the browser claims Ignore
    r = c.post("/api/events", json={**seen, "id": "EVT-B-10", "timestamp": "2026-11-25T23:00:00", "recommendation": "Ignore"})
    assert r.status_code == 201 and r.json()["recommendation"] == "Escalate"
    saved = next(e for e in c.get("/api/events").json() if e["id"] == "EVT-B-10")
    assert saved["recommendation"] == "Escalate" and saved["zoneName"] == "Server Room" and saved["evidence"]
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


@pytest.mark.parametrize("bad", [
    {"polygon": [[0.1, 0.1], [0.2, 0.2]]},                     # fewer than 4 points
    {"polygon": [[0.1, 0.1], [0.8, 0.1], [0.5, 0.8]]},         # not enough corners for a doorway
    {"polygon": [[0.1, 0.1], [1.4, 0.2], [0.3, 0.9]]},         # outside the image
    {"permitted_hours": [["25:00", "18:00"]]},                 # not a time
    {"id": "Bad Id!"},
    {"animal_response": "Ignore everything"},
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
