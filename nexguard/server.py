"""NexGuard server – connects the camera detector to the officer dashboard.

    python -m nexguard.server                  # http://localhost:8888
    python -m nexguard.server --https          # https://localhost:8443 (self-signed certificate)
    python -m nexguard.server --add-user sara --role officer

What it does
  • Serves the dashboard (dashboard/dist) and a JSON API.
  • Login with roles "officer" and "admin"; every API call except /api/health and
    /api/login needs a valid session (NFR5).
  • Reads detector events, stores officer decisions in an append-only encrypted
    audit log with the logged-in reviewer and time (FR9, FR10, NFR8).
  • Serves evidence images only to logged-in users, decrypting on the fly (NFR6).
  • Deletes data older than `retention_days` every hour (NFR9).
  • Locks an account for a few minutes after repeated wrong passwords, and warns users who
    still use a demo password (NFR5).
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import re
import getpass
import hashlib
import hmac
import json
import math
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from .decision_engine import (RESPONSES, AccessRecords, EntryEvent, access_rule_text, recommend,
                              should_report_entry)
from .secure_store import DEFAULT_DATA_DIR, ROOT, SAFE_ID, SecureStore

CONFIG_PATH = Path(os.environ.get("NEXGUARD_CONFIG", ROOT / "config" / "config.json"))
USERS_PATH = Path(os.environ.get("NEXGUARD_USERS", ROOT / "config" / "users.json"))
ACCESS_RECORDS_PATH = Path(os.environ.get("NEXGUARD_ACCESS_RECORDS", ROOT / "config" / "access_records.json"))
DIST = ROOT / "dashboard" / "dist"
SESSION_HOURS = 8
COOKIE = "nexguard_session"
DEMO_PASSWORDS = {"officer1": "officer123", "admin": "admin123"}
MAX_FAILED_LOGINS = 5              # per account, within LOCKOUT_SECONDS
MAX_FAILED_LOGINS_PER_CLIENT = 20  # per IP address (stops guessing across many accounts)
LOCKOUT_SECONDS = 300
MAX_SNAPSHOT_BYTES = 2_000_000
_users_lock = threading.RLock()


# ======================================================================== users
def hash_password(pw: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000)
    return f"pbkdf2_sha256$200000${salt.hex()}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, iters, salt, digest = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(dk.hex(), digest)
    except ValueError:
        return False


def load_users() -> dict:
    with _users_lock:
        if not USERS_PATH.exists():          # first run: demo accounts (change them!)
            _write_users({name: {"password": hash_password(pw),
                                 "role": "admin" if name == "admin" else "officer"}
                          for name, pw in DEMO_PASSWORDS.items()})
            print("Created demo accounts officer1/officer123 and admin/admin123 – change them "
                  "in the dashboard or with: python -m nexguard.server --add-user <name> --role <officer|admin>")
        return json.loads(USERS_PATH.read_text(encoding="utf-8"))


def _write_users(users: dict) -> None:
    tmp = USERS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(users, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)                 # password hashes: owner only
    except OSError:
        pass
    tmp.replace(USERS_PATH)                  # atomic: never a half-written users file


def set_password(name: str, pw: str, role: str | None = None) -> None:
    with _users_lock:
        users = load_users()
        old = users.get(name, {})
        users[name] = {"password": hash_password(pw), "role": role or old.get("role", "officer")}
        _write_users(users)


def uses_demo_password(name: str, users: dict | None = None) -> bool:
    u = (users or load_users()).get(name)
    return bool(u and name in DEMO_PASSWORDS and verify_password(DEMO_PASSWORDS[name], u["password"]))


def add_user(name: str, role: str):
    pw = getpass.getpass(f"Password for {name}: ")
    if len(pw) < 8:
        raise SystemExit("Password must have at least 8 characters.")
    set_password(name, pw, role)
    print(f"Saved user '{name}' with role '{role}'. Their existing sessions are logged out.")


class LoginLimiter:
    """Counts wrong passwords per account and per client; too many in LOCKOUT_SECONDS -> locked."""

    def __init__(self, clock=time.time):
        self.clock, self._fails, self._lock = clock, {}, threading.Lock()
        self._next_sweep = 0.0

    def _recent(self, key: str) -> list[float]:
        """Recent failures for `key`. Reading never stores anything, so trying endless made-up
        usernames can't fill the server's memory."""
        now = self.clock()
        if now >= self._next_sweep:                 # once a minute, forget expired entries
            self._next_sweep = now + 60
            for k in [k for k, ts in self._fails.items() if ts[-1] <= now - LOCKOUT_SECONDS]:
                del self._fails[k]
        return [t for t in self._fails.get(key, ()) if t > now - LOCKOUT_SECONDS]

    def retry_after(self, username: str, client: str) -> int:
        """Seconds until a login may be tried again (0 = allowed now)."""
        with self._lock:
            wait = 0.0
            for key, limit in ((f"user:{username.lower()}", MAX_FAILED_LOGINS),
                               (f"ip:{client}", MAX_FAILED_LOGINS_PER_CLIENT)):
                fails = self._recent(key)
                if len(fails) >= limit:
                    wait = max(wait, fails[-limit] + LOCKOUT_SECONDS - self.clock())
            return math.ceil(wait)

    def failed(self, username: str, client: str) -> None:
        with self._lock:
            for key in (f"user:{username.lower()}", f"ip:{client}"):   # only real failed attempts are stored
                self._fails[key] = self._recent(key) + [self.clock()]

    def succeeded(self, username: str) -> None:
        with self._lock:
            self._fails.pop(f"user:{username.lower()}", None)


# ======================================================================== API models
class Login(BaseModel):
    username: str = Field(max_length=80)
    password: str = Field(max_length=256)


class PasswordChange(BaseModel):
    currentPassword: str = Field(max_length=256)
    newPassword: str = Field(min_length=8, max_length=256)


class NewEvent(BaseModel):            # events found by the browser detector
    id: str = Field(pattern=SAFE_ID.pattern)        # also the snapshot's file name
    zoneId: str = Field(min_length=1, max_length=60)
    zoneName: str = Field(min_length=1, max_length=100)
    trackId: int = 0
    category: Literal["human", "animal", "vehicle"]
    detectedClass: str = Field(max_length=40)
    timestamp: str = Field(max_length=40)
    meanConfidence: float = Field(ge=0, le=1)
    partiallyVisible: bool
    appearedInside: bool
    # The server decides the response for configured zones (same rules as the Python detector);
    # these are only used for a zone the server does not know.
    recommendation: Literal["Ignore", "Notify", "Request Confirmation", "Escalate"] = "Request Confirmation"
    reason: str = Field(default="Detected in the browser; a security officer should verify.", max_length=500)
    evidence: list[str] = Field(default=[], max_length=20)
    snapshot: str = Field(default="", max_length=MAX_SNAPSHOT_BYTES * 4 // 3 + 64)  # data:image/jpeg;base64,…

    @field_validator("timestamp")
    @classmethod
    def _iso(cls, v):
        try:
            datetime.fromisoformat(v)
        except ValueError:
            raise ValueError("timestamp must be an ISO date-time, e.g. 2026-11-25T22:40:00") from None
        return v

    @field_validator("evidence")
    @classmethod
    def _evidence(cls, v):
        if any(len(x) > 300 for x in v):
            raise ValueError("each evidence line must be at most 300 characters")
        return v

    def snapshot_jpeg(self) -> bytes | None:
        """The decoded JPEG, None if no snapshot was sent; ValueError if it is not a JPEG."""
        if not self.snapshot:
            return None
        head, _, data = self.snapshot.partition(",")
        if head not in ("data:image/jpeg;base64", "data:image/jpg;base64"):
            raise ValueError("snapshot must be a base64 JPEG data URL")
        try:
            jpeg = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("snapshot is not valid base64") from None
        if not jpeg.startswith(b"\xff\xd8"):
            raise ValueError("snapshot is not a JPEG image")
        return jpeg


class Decision(BaseModel):
    status: Literal["on_hold", "resolved"]
    finalDecision: Optional[Literal["Ignore", "Notify", "Request Confirmation", "Escalate"]] = None
    overrideReason: Optional[str] = Field(default=None, max_length=500)
    secondGuard: Optional[str] = Field(default=None, max_length=80)


class ZoneIn(BaseModel):                # FR1: admin-defined restricted zone
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    name: str = Field(min_length=1, max_length=60)
    polygon: list[list[float]]
    permitted_hours: list[list[str]] = []
    requires_access_record: bool = True
    animal_response: Literal["Ignore", "Notify", "Request Confirmation", "Escalate"] = "Notify"

    @field_validator("polygon")
    @classmethod
    def _poly(cls, v):
        if len(v) < 4 or any(len(p) != 2 or not (0 <= p[0] <= 1 and 0 <= p[1] <= 1) for p in v):
            raise ValueError("a zone needs at least 4 points with coordinates between 0 and 1")
        return [[round(p[0], 4), round(p[1], 4)] for p in v]

    @field_validator("permitted_hours")
    @classmethod
    def _hours(cls, v):
        hhmm = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
        if any(len(w) != 2 or not all(hhmm.match(t) for t in w) for w in v):
            raise ValueError("permitted hours must be pairs of HH:MM times")
        return v


class SettingsIn(BaseModel):
    zones: list[ZoneIn] = Field(min_length=1)
    retention_days: float = Field(ge=1, le=3650)

    @field_validator("zones")
    @classmethod
    def _unique(cls, v):
        if len({z.id for z in v}) != len(v):
            raise ValueError("zone ids must be unique")
        return v


# ======================================================================== app
def create_app(data_dir: str | Path = DEFAULT_DATA_DIR, secure_cookies: bool = False) -> FastAPI:
    app = FastAPI(title="NexGuard API", version="1.1.0")
    store = SecureStore(data_dir)
    sessions: dict[str, dict] = {}
    sessions_lock = threading.Lock()
    write_lock = threading.Lock()         # check-then-write steps on events and decisions
    limiter = LoginLimiter()
    dummy_hash = hash_password(secrets.token_hex(16))   # unknown users cost the same time
    config = lambda: json.loads(CONFIG_PATH.read_text(encoding="utf-8"))  # noqa: E731

    # ---------------------------------------------------------------- security headers
    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")                     # no clickjacking
        h.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
        h.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")               # events never cached
        return response

    # ---------------------------------------------------------------- auth
    def current_user(request: Request) -> dict:
        token = request.cookies.get(COOKIE) or ""
        with sessions_lock:
            s = sessions.get(token)
            if not s or s["expires"] < time.time():
                sessions.pop(token, None)
                raise HTTPException(401, "Not logged in")
        # the account may have been removed, given a new role or a new password since login
        u = load_users().get(s["username"])
        if not u or u["password"] != s["password_hash"]:
            with sessions_lock:
                sessions.pop(token, None)
            raise HTTPException(401, "Session ended: the account was changed. Please log in again.")
        s["role"] = u["role"]
        s["token"] = token
        return s

    def admin_only(user: dict = Depends(current_user)) -> dict:
        if user["role"] != "admin":
            raise HTTPException(403, "Admin only")
        return user

    def public_user(s: dict) -> dict:
        return {"username": s["username"], "role": s["role"], "demoPassword": s["demo_password"]}

    @app.get("/api/health")
    def health():
        return {"ok": True, "service": "nexguard"}

    @app.post("/api/login")
    def login(body: Login, request: Request, response: Response):
        client = request.client.host if request.client else "unknown"
        wait = limiter.retry_after(body.username, client)
        if wait:
            raise HTTPException(429, f"Too many failed logins. Try again in {math.ceil(wait / 60)} "
                                     f"minute{'s' if wait > 60 else ''}.",
                                headers={"Retry-After": str(wait)})
        users = load_users()
        u = users.get(body.username)
        ok = verify_password(body.password, u["password"] if u else dummy_hash)
        if not (u and ok):
            limiter.failed(body.username, client)
            time.sleep(0.5)                                   # slow down guessing
            raise HTTPException(401, "Wrong username or password")
        limiter.succeeded(body.username)
        token = secrets.token_urlsafe(32)
        now = time.time()
        with sessions_lock:
            for t in [t for t, s in sessions.items() if s["expires"] < now]:
                del sessions[t]                               # forget expired sessions
            sessions[token] = {"username": body.username, "role": u["role"],
                               "password_hash": u["password"],
                               "demo_password": DEMO_PASSWORDS.get(body.username) == body.password,
                               "expires": now + SESSION_HOURS * 3600}
            s = sessions[token]
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict",
                            secure=secure_cookies, max_age=SESSION_HOURS * 3600)
        return public_user(s)

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        with sessions_lock:
            sessions.pop(request.cookies.get(COOKIE, ""), None)
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    def me(user: dict = Depends(current_user)):
        return public_user(user)

    @app.post("/api/me/password")
    def change_password(body: PasswordChange, request: Request, user: dict = Depends(current_user)):
        client = request.client.host if request.client else "unknown"
        name = user["username"]
        wait = limiter.retry_after(name, client)
        if wait:
            raise HTTPException(429, "Too many wrong passwords. Try again later.",
                                headers={"Retry-After": str(wait)})
        u = load_users().get(name)
        if not u or not verify_password(body.currentPassword, u["password"]):
            limiter.failed(name, client)
            raise HTTPException(403, "Current password is wrong")
        if body.newPassword == body.currentPassword:
            raise HTTPException(422, "The new password must be different from the current one")
        if body.newPassword in DEMO_PASSWORDS.values():
            raise HTTPException(422, "Choose a password that is not a demo password")
        set_password(name, body.newPassword)
        new_hash = load_users()[name]["password"]
        with sessions_lock:                       # log out the user's other sessions
            for t in [t for t, s in sessions.items() if s["username"] == name and t != user["token"]]:
                del sessions[t]
            user.update(password_hash=new_hash, demo_password=False)
        store.append("accounts.log", {"type": "password_changed", "username": name,
                                      "changed_at": datetime.now().isoformat(timespec="seconds"),
                                      "other_sessions_ended": True})
        return public_user(user)

    # ---------------------------------------------------------------- events
    def zone_by_id(cfg):
        return {z["id"]: z for z in cfg["zones"]}

    def latest_decisions() -> dict[str, dict]:
        out: dict[str, dict] = {}
        for d in store.read("decisions.log"):       # append-only: last record wins
            out[d["event_id"]] = d
        return out

    def to_api(e: dict, d: dict | None, zones: dict) -> dict:
        z = zones.get(e["zone_id"])
        return {
            "id": e["event_id"], "zoneId": e["zone_id"], "zoneName": e["zone_name"],
            "trackId": e.get("track_id", 0), "category": e["category"],
            "detectedClass": e["detected_class"], "timestamp": e["timestamp"],
            "meanConfidence": e["mean_confidence"], "partiallyVisible": e["partially_visible"],
            "appearedInside": e["appeared_inside"], "recommendation": e["recommendation"],
            "reason": e["reason"], "evidence": e.get("evidence", []),
            "snapshot": f"/api/snapshots/{e['event_id']}" if e.get("snapshot") else "",
            "accessRule": access_rule_text(z) if z else "",
            "latencyMs": e.get("latency_ms"), "source": e.get("source", "camera"),
            "status": (d or {}).get("status", "pending"),
            "finalDecision": (d or {}).get("final_decision"),
            "reviewer": (d or {}).get("reviewer"),
            "overrideReason": (d or {}).get("override_reason"),
            "secondGuard": (d or {}).get("second_guard"),
            "decidedAt": (d or {}).get("decided_at"),
        }

    @app.get("/api/events")
    def list_events(user: dict = Depends(current_user)):
        zones, decisions = zone_by_id(config()), latest_decisions()
        events = [to_api(e, decisions.get(e["event_id"]), zones) for e in store.read("events.log")]
        # Records are plain JSON already: skip FastAPI's generic encoder for large event lists.
        return JSONResponse(sorted(events, key=lambda e: e["timestamp"], reverse=True))

    @app.get("/api/events/stream")
    async def event_stream(request: Request, user: dict = Depends(current_user)):
        """Notify connected dashboards as soon as either event or decision logs change.

        The detector runs in a separate process, so this watches the shared log files and
        emits a small invalidation message. The dashboard then reloads the authorized API
        response, keeping event data out of the long-lived stream.
        """
        del user
        watched = (store.dir / "events.log", store.dir / "decisions.log")

        def signature():
            out = []
            for path in watched:
                try:
                    stat = path.stat()
                    out.append((stat.st_mtime_ns, stat.st_size))
                except OSError:
                    out.append((0, 0))
            return tuple(out)

        async def updates():
            last = signature()
            last_ping = time.monotonic()
            # Read once after connecting to cover an event created between the initial GET
            # and EventSource connection.
            yield "event: change\ndata: {}\n\n"
            while not await request.is_disconnected():
                await asyncio.sleep(0.25)
                current = signature()
                if current != last:
                    last = current
                    yield "event: change\ndata: {}\n\n"
                    last_ping = time.monotonic()
                elif time.monotonic() - last_ping >= 15:
                    yield ": keep-alive\n\n"
                    last_ping = time.monotonic()

        return StreamingResponse(
            updates(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )


    # Badge swipes for browser events. A granted swipe authorizes one entry, so the records are
    # kept between requests and reloaded only when the file changes.
    access = {"mtime": None, "records": AccessRecords(None)}

    def access_records() -> AccessRecords:
        try:
            mtime = ACCESS_RECORDS_PATH.stat().st_mtime_ns
        except OSError:
            access.update(mtime=None, records=AccessRecords(None))   # access system unavailable
            return access["records"]
        if mtime != access["mtime"]:
            try:
                access.update(mtime=mtime, records=AccessRecords(
                    json.loads(ACCESS_RECORDS_PATH.read_text(encoding="utf-8"))))
            except (OSError, ValueError, KeyError, TypeError):
                access.update(mtime=mtime, records=AccessRecords(None))
        return access["records"]

    @app.post("/api/events", status_code=201)
    def add_event(ev: NewEvent, response: Response, user: dict = Depends(current_user)):
        cfg = config()
        zone = zone_by_id(cfg).get(ev.zoneId)
        if zone is not None:                # decide with the same rules as the Python detector
            rules = {"badge_window_seconds": 30, "uncertain_confidence": 0.55, **cfg}
            with write_lock:
                records = access_records()
                if not should_report_entry(ev.category, datetime.fromisoformat(ev.timestamp), zone, records, rules):
                    response.status_code = 200      # authorized entry: nothing to review
                    return {"ok": True, "id": ev.id, "reported": False}
                entry = EntryEvent(event_id=ev.id, zone_id=zone["id"], zone_name=zone["name"], track_id=ev.trackId,
                                   category=ev.category, detected_class=ev.detectedClass, timestamp=ev.timestamp,
                                   mean_confidence=ev.meanConfidence, partially_visible=ev.partiallyVisible,
                                   appeared_inside=ev.appearedInside)
                ev.recommendation, ev.reason, ev.evidence = recommend(entry, zone, records, rules)
            ev.zoneName = zone["name"]
        try:
            jpeg = ev.snapshot_jpeg()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if jpeg is not None and len(jpeg) > MAX_SNAPSHOT_BYTES:
            raise HTTPException(413, "Snapshot is too large")
        with write_lock:                    # two uploads of the same event: only one is kept
            if any(e["event_id"] == ev.id for e in store.read("events.log")):
                raise HTTPException(409, "Event already exists")
            snap = store.save_snapshot(ev.id, jpeg) if jpeg else ""
            store.append("events.log", {
                "event_id": ev.id, "zone_id": ev.zoneId, "zone_name": ev.zoneName,
                "track_id": ev.trackId, "category": ev.category, "detected_class": ev.detectedClass,
                "timestamp": ev.timestamp, "mean_confidence": ev.meanConfidence,
                "partially_visible": ev.partiallyVisible, "appeared_inside": ev.appearedInside,
                "recommendation": ev.recommendation, "reason": ev.reason, "evidence": ev.evidence,
                "snapshot": snap, "recorded_at": datetime.now().isoformat(timespec="seconds"),
                "source": f"browser ({user['username']})"})
        return {"ok": True, "id": ev.id, "reported": True, "recommendation": ev.recommendation, "reason": ev.reason}

    @app.post("/api/admin/events/clear-review")
    def clear_review_queue(user: dict = Depends(admin_only)):
        """Delete every event that has no final decision yet (pending or on hold), with its
        snapshot, e.g. after testing. Resolved events stay in Decision History."""
        with write_lock:
            decisions = latest_decisions()
            undecided = {e["event_id"] for e in store.read("events.log")
                         if (decisions.get(e["event_id"]) or {}).get("status") != "resolved"}
            deleted = store.delete_events(undecided)
            store.append("maintenance.log", {"type": "events_cleared", "username": user["username"],
                                             "changed_at": datetime.now().isoformat(timespec="seconds"),
                                             "deleted_events": deleted})
        return {"deleted_events": deleted}

    @app.get("/api/snapshots/{event_id}")
    def snapshot(event_id: str, user: dict = Depends(current_user)):
        ev = next((e for e in store.read("events.log") if e["event_id"] == event_id), None)
        data = store.load_snapshot(ev["snapshot"]) if ev and ev.get("snapshot") else None
        if data is None:
            raise HTTPException(404, "No snapshot")
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    # ---------------------------------------------------------------- decisions

    @app.post("/api/events/{event_id}/decision")
    def decide(event_id: str, body: Decision, user: dict = Depends(current_user)):
        ev = next((e for e in store.read("events.log") if e["event_id"] == event_id), None)
        if not ev:
            raise HTTPException(404, "Unknown event")
        if body.status == "resolved" and body.finalDecision not in RESPONSES:
            raise HTTPException(422, "A resolved event needs a final decision")
        overridden = body.finalDecision and body.finalDecision != ev["recommendation"]
        if overridden and not (body.overrideReason or "").strip():
            raise HTTPException(422, "Overriding the AI needs a reason")
        with write_lock:            # two officers deciding at once: the second one gets 409
            prev = latest_decisions().get(event_id)
            if prev and prev["status"] == "resolved":
                raise HTTPException(409, f"Event already resolved by {prev.get('reviewer', 'another officer')}")
            record = {"event_id": event_id, "status": body.status,
                      "ai_recommendation": ev["recommendation"], "final_decision": body.finalDecision,
                      "override_reason": (body.overrideReason or "").strip() or None,
                      "second_guard": (body.secondGuard or "").strip() or None,
                      "reviewer": user["username"], "reviewer_role": user["role"],
                      "decided_at": datetime.now().isoformat(timespec="seconds")}
            store.append("decisions.log", record)
        return record

    # ---------------------------------------------------------------- admin
    @app.get("/api/admin/settings")
    def get_settings(user: dict = Depends(admin_only)):
        cfg = config()
        return {"zones": cfg["zones"], "retention_days": cfg.get("retention_days", 30)}

    @app.put("/api/admin/settings")
    def put_settings(body: SettingsIn, user: dict = Depends(admin_only)):
        cfg = config()
        before = {"zones": cfg["zones"], "retention_days": cfg.get("retention_days", 30)}
        cfg["zones"] = [z.model_dump() for z in body.zones]
        cfg["retention_days"] = body.retention_days
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)                       # atomic: the detector never reads half a file
        store.append("settings.log", {"changed_by": user["username"],
                                      "changed_at": datetime.now().isoformat(timespec="seconds"),
                                      "before": before, "after": {"zones": cfg["zones"],
                                                                  "retention_days": body.retention_days}})
        return {"zones": cfg["zones"], "retention_days": body.retention_days}

    @app.get("/api/admin/settings/history")
    def settings_history(user: dict = Depends(admin_only)):
        return [{"changed_by": r["changed_by"], "changed_at": r["changed_at"],
                 "zones": len(r["after"]["zones"]), "retention_days": r["after"]["retention_days"]}
                for r in reversed(store.read("settings.log"))]

    @app.get("/api/audit")
    def audit(user: dict = Depends(admin_only)):
        entries = []
        for event in store.read("events.log"):
            entries.append({
                "type": "event_created",
                "timestamp": event.get("recorded_at", event.get("timestamp", "")),
                "actor": event.get("source", "system"),
                "event_id": event["event_id"],
                "summary": f"{event['category']} detected in {event['zone_name']}",
                "details": {
                    "zone_id": event["zone_id"],
                    "detected_class": event["detected_class"],
                    "recommendation": event["recommendation"],
                    "reason": event["reason"],
                },
            })
        for decision in store.read("decisions.log"):
            entries.append({
                "type": "decision",
                "timestamp": decision.get("decided_at", ""),
                "actor": decision.get("reviewer", "unknown"),
                "event_id": decision["event_id"],
                "summary": f"{decision['status']}: {decision.get('final_decision') or 'on hold'}",
                "details": decision,
            })
        for change in store.read("settings.log"):
            entries.append({
                "type": "settings_changed",
                "timestamp": change.get("changed_at", ""),
                "actor": change.get("changed_by", "unknown"),
                "event_id": None,
                "summary": "Restricted-zone settings updated",
                "details": {"before": change.get("before"), "after": change.get("after")},
            })
        for change in store.read("maintenance.log"):
            entries.append({
                "type": "events_cleared",
                "timestamp": change.get("changed_at", ""),
                "actor": change.get("username", "unknown"),
                "event_id": None,
                "summary": f"Events to review cleared: {change.get('deleted_events', 0)} undecided events deleted",
                "details": change,
            })
        for change in store.read("accounts.log"):
            entries.append({
                "type": change.get("type", "account_changed"),
                "timestamp": change.get("changed_at", ""),
                "actor": change.get("username", "unknown"),
                "event_id": None,
                "summary": "Password changed; the user's other sessions were logged out",
                "details": change,
            })
        return JSONResponse(sorted(entries, key=lambda entry: entry["timestamp"], reverse=True))

    @app.get("/api/settings")
    def settings(user: dict = Depends(current_user)):
        cfg = config()
        return {"retention_days": cfg.get("retention_days", 30),
                "zones": [{"id": z["id"], "name": z["name"], "polygon": z["polygon"],
                           "permitted_hours": z.get("permitted_hours", []),
                           "requires_access_record": z.get("requires_access_record", True),
                           "animal_response": z.get("animal_response", "Notify"),
                           "accessRule": access_rule_text(z)}
                          for z in cfg["zones"]]}

    @app.post("/api/admin/retention")
    def run_retention(days: Optional[float] = None, user: dict = Depends(admin_only)):
        return store.purge_older_than(days if days is not None else config().get("retention_days", 30))

    def retention_loop():
        while True:
            try:
                r = store.purge_older_than(config().get("retention_days", 30))
                if r["deleted_events"]:
                    print(f"[retention] deleted {r['deleted_events']} old events")
            except Exception as exc:          # never stop the server
                print("[retention] error:", exc)
            time.sleep(3600)

    threading.Thread(target=retention_loop, daemon=True).start()

    # ---------------------------------------------------------------- dashboard
    if DIST.exists():
        app.mount("/", StaticFiles(directory=DIST, html=True), name="dashboard")
    else:
        @app.get("/", response_class=HTMLResponse)
        def no_dashboard():
            return "<h2>NexGuard API is running.</h2><p>Build the dashboard: <code>cd dashboard && npm install && npm run build</code></p>"
    return app


# ======================================================================== https
def ensure_cert(data_dir: Path) -> tuple[str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    tls = Path(data_dir) / "tls"
    tls.mkdir(parents=True, exist_ok=True)
    key_p, cert_p = tls / "key.pem", tls / "cert.pem"
    if not cert_p.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(datetime.now(timezone.utc) - timedelta(days=1))
                .not_valid_after(datetime.now(timezone.utc) + timedelta(days=365))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
                .sign(key, hashes.SHA256()))
        key_p.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                            serialization.PrivateFormat.TraditionalOpenSSL,
                                            serialization.NoEncryption()))
        cert_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(key_p), str(cert_p)


def main():
    import uvicorn
    p = argparse.ArgumentParser(description="NexGuard server")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int)
    p.add_argument("--https", action="store_true", help="encrypt traffic (self-signed certificate)")
    p.add_argument("--data", default=str(DEFAULT_DATA_DIR))
    p.add_argument("--add-user", metavar="NAME")
    p.add_argument("--role", choices=["officer", "admin"], default="officer")
    a = p.parse_args()
    if a.add_user:
        return add_user(a.add_user, a.role)
    users = load_users()
    weak = [n for n in DEMO_PASSWORDS if uses_demo_password(n, users)]
    if weak:
        print(f"WARNING: {' and '.join(weak)} still {'uses' if len(weak) == 1 else 'use'} the demo "
              "password. Change it in the dashboard (Change password) before real use.")
    app = create_app(a.data, secure_cookies=a.https)
    if a.https:
        key, cert = ensure_cert(Path(a.data))
        port = a.port or 8443
        print(f"NexGuard dashboard: https://localhost:{port}  (accept the self-signed certificate)")
        uvicorn.run(app, host=a.host, port=port, ssl_keyfile=key, ssl_certfile=cert, log_level="warning")
    else:
        port = a.port or 8888
        print(f"NexGuard dashboard: http://localhost:{port}")
        uvicorn.run(app, host=a.host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
