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
import mimetypes
import os
import secrets
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional

from cryptography.fernet import InvalidToken
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator

from .decision_engine import (RESPONSES, AccessRecords, EntryEvent, access_rule_text, escalate_long_stay,
                              recommend, should_report_entry, within_permitted_hours, work_time_active,
                              work_time_settings)
from . import clips, notify, report
from .detector_control import Cameras
from .secure_store import DEFAULT_DATA_DIR, ROOT, SAFE_ID, SecureStore

CONFIG_PATH = Path(os.environ.get("NEXGUARD_CONFIG", ROOT / "config" / "config.json"))
USERS_PATH = Path(os.environ.get("NEXGUARD_USERS", ROOT / "config" / "users.json"))
ACCESS_RECORDS_PATH = Path(os.environ.get("NEXGUARD_ACCESS_RECORDS", ROOT / "config" / "access_records.json"))
DIST = ROOT / "dashboard" / "dist"
# the browser AI files: some systems (Windows) don't know these types, and browsers need application/wasm
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/octet-stream", ".onnx")
SESSION_HOURS = 8
COOKIE = "nexguard_session"
DEMO_PASSWORDS = {name: value for name in ("officer1", "admin", "chief1")
                  if (value := os.environ.get(f"NEXGUARD_{name.upper()}_PASSWORD"))}
ROLES = ("officer", "chief", "admin")       # chief = chief of security
HIGH_RANKS = {"admin", "chief"}             # may switch work time and manage / start / stop cameras
DEMO_ROLES = {"officer1": "officer", "admin": "admin", "chief1": "chief"}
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
            initial = {name: DEMO_PASSWORDS.get(name) or secrets.token_urlsafe(15) for name in DEMO_ROLES}
            _write_users({name: {"password": hash_password(pw), "role": DEMO_ROLES[name]}
                          for name, pw in initial.items()})
            print("Created initial accounts. Save generated passwords securely; they are shown only once.")
            for name, pw in initial.items():
                if name not in DEMO_PASSWORDS:
                    print(f"Initial password for {name}: {pw}", flush=True)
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


def ensure_chief_account() -> None:
    """Older installations receive a chief account once, with a generated or configured password."""
    with _users_lock:
        users = load_users()
        if not any(u.get("role") == "chief" for u in users.values()) and "chief1" not in users:
            pw = DEMO_PASSWORDS.get("chief1") or secrets.token_urlsafe(15)
            users["chief1"] = {"password": hash_password(pw), "role": "chief"}
            _write_users(users)
            print("Added the chief-of-security account.")
            if "chief1" not in DEMO_PASSWORDS:
                print(f"Initial password for chief1: {pw}", flush=True)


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
    camera: str = Field(default="", max_length=80)  # the browser camera's name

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


class StayIn(BaseModel):              # time in zone of an event's person, sent while they stay
    seconds: float = Field(ge=0, le=7 * 24 * 3600)
    state: Literal["inside", "left", "stopped"]
    snapshot: str = Field(default="", max_length=MAX_SNAPSHOT_BYTES * 4 // 3 + 64)   # second picture, once

    snapshot_jpeg = NewEvent.snapshot_jpeg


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
    kind: Literal["area", "door"] = "area"      # area on the floor, or a door frame (4 corners)
    work_time_allowed: bool = True              # staff may be here during 👷 work time (not reported)

    @model_validator(mode="after")
    def _door(self):
        if self.kind == "door" and len(self.polygon) != 4:
            raise ValueError("a door needs exactly 4 corners: the two top corners of the door frame and the two on the floor")
        return self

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


HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


class WorkTimeIn(BaseModel):            # the switch (always), and the schedule when it is changed
    enabled: bool
    start: Optional[str] = Field(default=None, pattern=HHMM)
    end: Optional[str] = Field(default=None, pattern=HHMM)
    days: Optional[list[int]] = Field(default=None, min_length=1, max_length=7)

    @field_validator("days")
    @classmethod
    def _days(cls, v):
        if v is not None and any(d not in range(7) for d in v):
            raise ValueError("days are 0 (Monday) to 6 (Sunday)")
        return sorted(set(v)) if v is not None else v


class WhatsAppIn(BaseModel):           # phone alerts; token and ID may be left out to keep the saved ones
    phone_number_id: Optional[str] = Field(default=None, pattern=r"^[0-9]{5,30}$")
    access_token: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9_|.-]{20,1000}$")
    recipients: list[str] = Field(min_length=1, max_length=20)
    send_snapshot: bool = True
    template: str = Field(default="", pattern=r"^[a-z0-9_]{0,512}$")
    template_language: str = Field(default="en", pattern=r"^[a-z]{2,3}(_[A-Z]{2})?$")

    @field_validator("recipients")
    @classmethod
    def _phones(cls, v):
        out = []
        for number in v:
            d = notify.phone_digits(number)
            if not 8 <= len(d) <= 15:
                raise ValueError(f"{number!r}: write the phone number with its country code, e.g. +212 612 345 678")
            if d not in out:
                out.append(d)
        return out


class CameraIn(BaseModel):              # 📹 Cameras page
    name: str = Field(min_length=1, max_length=60)
    location: str = Field(default="", max_length=80)
    kind: Literal["local", "network"]
    index: int = Field(default=0, ge=0, le=9)          # this computer's camera: 0 built-in, 1… USB
    address: str = Field(default="", max_length=510)   # network camera; empty when editing = keep it
    zones: list[str] = Field(default=[], max_length=50)   # empty: all zones
    show: bool = True

    @field_validator("name", "location")
    @classmethod
    def _strip(cls, v):
        return v.strip()


class ReportScheduleIn(BaseModel):      # 📄 daily report sent on WhatsApp every day at `time`
    enabled: bool
    time: str = Field(default="07:00", pattern=HHMM)


class MarkerIn(BaseModel):              # 🗺 a camera or a zone placed on the floor plan
    kind: Literal["camera", "zone"]
    id: str = Field(min_length=1, max_length=60)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class FloorPlanIn(BaseModel):
    markers: list[MarkerIn] = Field(default=[], max_length=200)


class SettingsIn(BaseModel):
    zones: list[ZoneIn] = Field(min_length=1)
    retention_days: float = Field(ge=1, le=3650)
    # alerts and timing (left unchanged when not sent)
    stay_escalate_seconds: Optional[float] = Field(default=None, ge=0, le=24 * 3600)
    second_snapshot_seconds: Optional[float] = Field(default=None, ge=0.5, le=60)
    reminder_minutes: Optional[float] = Field(default=None, ge=1, le=24 * 60)

    @field_validator("zones")
    @classmethod
    def _unique(cls, v):
        if len({z.id for z in v}) != len(v):
            raise ValueError("zone ids must be unique")
        return v


# ======================================================================== app
def create_app(data_dir: str | Path = DEFAULT_DATA_DIR, secure_cookies: bool = False,
               background: bool = True) -> FastAPI:
    app = FastAPI(title="NexGuard API", version="1.1.0")
    store = SecureStore(data_dir)
    sessions: dict[str, dict] = {}
    sessions_lock = threading.Lock()
    write_lock = threading.Lock()         # check-then-write steps on events and decisions
    config_lock = threading.Lock()        # read-change-write of config.json
    limiter = LoginLimiter()
    dummy_hash = hash_password(secrets.token_hex(16))   # unknown users cost the same time
    config = lambda: json.loads(CONFIG_PATH.read_text(encoding="utf-8"))  # noqa: E731

    def save_config(cfg: dict):
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)                       # atomic: the detector never reads half a file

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

    def high_rank(user: dict = Depends(current_user)) -> dict:
        if user["role"] not in HIGH_RANKS:
            raise HTTPException(403, "Only an admin or the chief of security can do this")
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

    def effective(e: dict, d: dict | None, stay: dict | None, cfg: dict) -> tuple[str, str, list]:
        """The AI's response, raised to Escalate once the person stayed longer than
        `stay_escalate_seconds`. A resolved event keeps what the AI said when it was decided."""
        if d and d.get("status") == "resolved":
            return d.get("ai_recommendation") or e["recommendation"], e["reason"], e.get("evidence", [])
        return escalate_long_stay(e["recommendation"], e["reason"], e.get("evidence", []), e["category"],
                                  (stay or {}).get("seconds"), cfg.get("stay_escalate_seconds", 60))

    def to_api(e: dict, d: dict | None, zones: dict, stay: dict | None = None, cfg: dict | None = None,
               clips: set | frozenset = frozenset()) -> dict:
        z = zones.get(e["zone_id"])
        rec, reason, evidence = effective(e, d, stay, cfg or {})
        return {
            "id": e["event_id"], "zoneId": e["zone_id"], "zoneName": e["zone_name"],
            "trackId": e.get("track_id", 0), "category": e["category"],
            "detectedClass": e["detected_class"], "timestamp": e["timestamp"],
            "meanConfidence": e["mean_confidence"], "partiallyVisible": e["partially_visible"],
            "appearedInside": e["appeared_inside"], "recommendation": rec,
            "reason": reason, "evidence": evidence,
            "snapshot": f"/api/snapshots/{e['event_id']}" if e.get("snapshot") else "",
            "snapshot2": f"/api/snapshots/{e['event_id']}?n=2" if (stay or {}).get("snapshot2") else "",
            "clip": f"/api/clips/{e['event_id']}" if e["event_id"] in clips else "",
            "staySeconds": (stay or {}).get("seconds"), "stayState": (stay or {}).get("state"),
            "accessRule": access_rule_text(z) if z else "",
            "latencyMs": e.get("latency_ms"), "source": e.get("source", "camera"),
            "camera": e.get("camera") or ("Live camera" if str(e.get("source", "")).startswith("browser") else ""),
            "recordedAt": e.get("recorded_at"),
            "status": (d or {}).get("status", "pending"),
            "finalDecision": (d or {}).get("final_decision"),
            "reviewer": (d or {}).get("reviewer"),
            "overrideReason": (d or {}).get("override_reason"),
            "secondGuard": (d or {}).get("second_guard"),
            "decidedAt": (d or {}).get("decided_at"),
        }

    def all_events() -> list[dict]:
        cfg = config()
        zones, decisions, stays, clips = zone_by_id(cfg), latest_decisions(), store.stays(), store.clip_ids()
        return [to_api(e, decisions.get(e["event_id"]), zones, stays.get(e["event_id"]), cfg, clips)
                for e in store.read("events.log")]

    @app.get("/api/events")
    def list_events(user: dict = Depends(current_user)):
        events = all_events()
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
        # the snapshots folder changes when a video clip arrives (a few seconds after its event)
        watched = (store.dir / "events.log", store.dir / "decisions.log", store.dir / "stays.log", store.snap_dir)

        def signature(paths=watched):
            out = []
            for path in paths:
                try:
                    stat = path.stat()
                    out.append((stat.st_mtime_ns, stat.st_size))
                except OSError:
                    out.append((0, 0))
            return tuple(out)

        async def updates():
            last, last_cfg = signature(), signature((CONFIG_PATH,))
            last_ping = time.monotonic()
            # Read once after connecting to cover an event created between the initial GET
            # and EventSource connection.
            yield "event: change\ndata: {}\n\n"
            while not await request.is_disconnected():
                await asyncio.sleep(0.25)
                current, cfg_now = signature(), signature((CONFIG_PATH,))
                if cfg_now != last_cfg:               # work time switched, zones edited: show it at once
                    last_cfg = cfg_now
                    yield "event: settings\ndata: {}\n\n"
                    last_ping = time.monotonic()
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
                ts = datetime.fromisoformat(ev.timestamp)
                if not should_report_entry(ev.category, ts, zone, records, rules):
                    response.status_code = 200      # authorized entry: nothing to review
                    work_time = work_time_active(ts, rules) and zone.get("work_time_allowed", True)
                    wt = work_time_settings(rules)
                    reason = (f"work time ({wt['start']}–{wt['end']}): employees may be in this zone" if work_time
                              else "authorized entry (valid badge, or no badge needed in this zone)")
                    return {"ok": True, "id": ev.id, "reported": False, "reason": reason}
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
                "source": f"browser ({user['username']})", "camera": ev.camera.strip() or "Live camera"})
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

    @app.post("/api/events/{event_id}/stay")
    def event_stay(event_id: str, body: StayIn, user: dict = Depends(current_user)):
        """How long the event's person has been in the zone (sent by the browser camera while
        they stay), with the second snapshot once. Past `stay_escalate_seconds` the event's
        recommendation becomes Escalate."""
        if not any(e["event_id"] == event_id for e in store.read("events.log")):
            raise HTTPException(404, "Unknown event")
        try:
            jpeg = body.snapshot_jpeg()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if jpeg is not None and len(jpeg) > MAX_SNAPSHOT_BYTES:
            raise HTTPException(413, "Snapshot is too large")
        with write_lock:
            r = store.record_stay(event_id, body.seconds, body.state, jpeg)
        return {"ok": True, "seconds": r["seconds"], "state": r["state"]}

    @app.get("/api/snapshots/{event_id}")
    def snapshot(event_id: str, n: int = 1, user: dict = Depends(current_user)):
        ev = next((e for e in store.read("events.log") if e["event_id"] == event_id), None)
        name = (ev or {}).get("snapshot") if n == 1 else store.stays().get(event_id, {}).get("snapshot2") if ev else None
        data = store.load_snapshot(name) if name else None
        if data is None:
            raise HTTPException(404, "No snapshot")
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    # ---------------------------------------------------------------- event video clips
    @app.post("/api/events/{event_id}/clip", status_code=201)
    async def upload_clip(event_id: str, request: Request, user: dict = Depends(current_user)):
        """The browser camera's clip of an event (5 s before, 10 s after), once."""
        body = await request.body()
        try:
            clips.unpack(body)
        except clips.ClipError as exc:
            raise HTTPException(413 if "too large" in str(exc) else 422, str(exc)) from None
        if not any(e["event_id"] == event_id for e in store.read("events.log")):
            raise HTTPException(404, "Unknown event")
        if event_id in store.clip_ids():
            raise HTTPException(409, "This event already has a clip")
        store.save_clip(event_id, body)
        return {"ok": True}

    @app.get("/api/clips/{event_id}")
    def get_clip(event_id: str, format: str = "", user: dict = Depends(current_user)):
        """The clip for the dashboard's player, or ?format=mp4|webm to download it as a video."""
        data = store.load_clip(event_id)
        if data is None:
            raise HTTPException(404, "No clip for this event")
        if format in ("mp4", "webm"):
            try:
                video = clips.to_video(data, webm=format == "webm")
            except (clips.ClipError, SystemExit, OSError) as exc:
                raise HTTPException(500, f"The video could not be made: {exc}") from None
            return Response(video, media_type=f"video/{format}", headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": f'attachment; filename="NexGuard-{event_id}.{format}"'})
        return Response(data, media_type="application/octet-stream", headers={"Cache-Control": "private, no-store"})

    # ---------------------------------------------------------------- decisions

    @app.post("/api/events/{event_id}/decision")
    def decide(event_id: str, body: Decision, user: dict = Depends(current_user)):
        ev = next((e for e in store.read("events.log") if e["event_id"] == event_id), None)
        if not ev:
            raise HTTPException(404, "Unknown event")
        if body.status == "resolved" and body.finalDecision not in RESPONSES:
            raise HTTPException(422, "A resolved event needs a final decision")
        # what the officer saw: raised to Escalate after a long stay
        ai_rec = effective(ev, latest_decisions().get(event_id), store.stays().get(event_id), config())[0]
        overridden = body.finalDecision and body.finalDecision != ai_rec
        if overridden and not (body.overrideReason or "").strip():
            raise HTTPException(422, "Overriding the AI needs a reason")
        with write_lock:            # two officers deciding at once: the second one gets 409
            prev = latest_decisions().get(event_id)
            if prev and prev["status"] == "resolved":
                raise HTTPException(409, f"Event already resolved by {prev.get('reviewer', 'another officer')}")
            record = {"event_id": event_id, "status": body.status,
                      "ai_recommendation": ai_rec, "final_decision": body.finalDecision,
                      "override_reason": (body.overrideReason or "").strip() or None,
                      "second_guard": (body.secondGuard or "").strip() or None,
                      "reviewer": user["username"], "reviewer_role": user["role"],
                      "decided_at": datetime.now().isoformat(timespec="seconds")}
            store.append("decisions.log", record)
        return record

    # ---------------------------------------------------------------- admin
    TIMING = {"stay_escalate_seconds": 60, "second_snapshot_seconds": 2, "reminder_minutes": 5}

    @app.get("/api/admin/settings")
    def get_settings(user: dict = Depends(admin_only)):
        cfg = config()
        return {"zones": cfg["zones"], "retention_days": cfg.get("retention_days", 30),
                **{k: cfg.get(k, v) for k, v in TIMING.items()}}

    @app.put("/api/admin/settings")
    def put_settings(body: SettingsIn, user: dict = Depends(admin_only)):
        with config_lock:
            cfg = config()
            before = {"zones": cfg["zones"], "retention_days": cfg.get("retention_days", 30)}
            cfg["zones"] = [z.model_dump() for z in body.zones]
            cfg["retention_days"] = body.retention_days
            for k in TIMING:
                if getattr(body, k) is not None:
                    before[k] = cfg.get(k, TIMING[k])
                    cfg[k] = getattr(body, k)
            save_config(cfg)
        store.append("settings.log", {"changed_by": user["username"],
                                      "changed_at": datetime.now().isoformat(timespec="seconds"),
                                      "before": before, "after": {"zones": cfg["zones"],
                                                                  "retention_days": body.retention_days}})
        return {"zones": cfg["zones"], "retention_days": body.retention_days,
                **{k: cfg.get(k, v) for k, v in TIMING.items()}}

    @app.put("/api/admin/work-time")
    def set_work_time(body: WorkTimeIn, user: dict = Depends(high_rank)):
        """👷 Work time: while switched on and inside its schedule, people in a zone during its
        permitted hours are not reported (employees at work); in zones that allow staff during
        work time, also outside their own permitted hours. Switching it off works at any time,
        also during work hours. Applies at once to browser cameras and the Python detector."""
        with config_lock:
            cfg = config()
            before = work_time_settings(cfg)
            wt = {**before, "enabled": body.enabled,
                  **{k: getattr(body, k) for k in ("start", "end", "days") if getattr(body, k) is not None}}
            cfg["work_time"] = wt
            cfg.pop("work_time_mode", None)               # replaced by work_time.enabled
            save_config(cfg)
        record = {"type": "work_time_changed", "username": user["username"],
                  "changed_at": datetime.now().isoformat(timespec="seconds"), "enabled": body.enabled}
        if (wt["start"], wt["end"], wt["days"]) != (before["start"], before["end"], before["days"]):
            record["schedule"] = {"start": wt["start"], "end": wt["end"], "days": wt["days"]}
        store.append("maintenance.log", record)
        return work_time_view(wt)

    def work_time_view(wt: dict) -> dict:
        now = datetime.now()
        return {"work_time": {**wt, "active_now": work_time_active(now, {"work_time": wt})},
                "work_time_mode": wt["enabled"]}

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
            kind = change.get("type", "events_cleared")
            sched = change.get("schedule")
            summary = {
                "work_time_changed": ("Work time switched ON" if change.get("enabled") else "Work time switched OFF")
                + (f"; schedule {sched['start']}–{sched['end']}" if sched else ""),
                "phone_alerts_changed": "Phone alerts (WhatsApp) " + ("set up" if change.get("enabled") else "turned off"),
                "detector_started": f"Security-camera detector started ({change.get('source', '')})",
                "detector_stopped": "Security-camera detector stopped",
                "camera_added": f"Camera added: {change.get('camera', '')}",
                "camera_problem": f"Camera problem: {change.get('camera', '')}: {change.get('message', '')}",
                "daily_report_sent": f"Daily report of {change.get('day', '')} sent on WhatsApp",
                "report_schedule_changed": "Daily report " + (f"sent every day at {change.get('time')}" if change.get("enabled") else "no longer sent automatically"),
                "floor_plan_changed": "Floor plan picture changed",
                "camera_changed": f"Camera changed: {change.get('camera', '')}",
                "camera_removed": f"Camera removed: {change.get('camera', '')}",
                "camera_started": f"Camera started watching: {change.get('camera', '')}",
                "camera_stopped": f"Camera stopped watching: {change.get('camera', '')}",
            }.get(kind, f"Events to review cleared: {change.get('deleted_events', 0)} undecided events deleted")
            entries.append({
                "type": kind,
                "timestamp": change.get("changed_at", ""),
                "actor": change.get("username", "unknown"),
                "event_id": None,
                "summary": summary,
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
                **work_time_view(work_time_settings(cfg)),
                "reminder_minutes": cfg.get("reminder_minutes", 5),
                "stay_escalate_seconds": cfg.get("stay_escalate_seconds", 60),
                "second_snapshot_seconds": cfg.get("second_snapshot_seconds", 2),
                "whatsapp": notify.whatsapp_status(full=user["role"] == "admin"),
                "work_time_changed": next(({"by": r.get("username"), "at": r.get("changed_at")}
                                           for r in reversed(store.read("maintenance.log"))
                                           if r.get("type") == "work_time_changed"), None),
                "zones": [{"id": z["id"], "name": z["name"], "polygon": z["polygon"],
                           "permitted_hours": z.get("permitted_hours", []),
                           "requires_access_record": z.get("requires_access_record", True),
                           "animal_response": z.get("animal_response", "Notify"),
                           "kind": z.get("kind", "area"),
                           "work_time_allowed": z.get("work_time_allowed", True),
                           "accessRule": access_rule_text(z)}
                          for z in cfg["zones"]]}

    # ---------------------------------------------------------------- phone alerts set-up (admin)
    def phone_log(user: dict, enabled: bool):
        store.append("maintenance.log", {"type": "phone_alerts_changed", "username": user["username"],
                                         "changed_at": datetime.now().isoformat(timespec="seconds"), "enabled": enabled})

    @app.put("/api/admin/whatsapp")
    def setup_whatsapp(body: WhatsAppIn, user: dict = Depends(admin_only)):
        """Connects WhatsApp (Meta's Cloud API): checks the phone number ID and access token, saves
        them with the officers' phone numbers (config/whatsapp.json, not in git) and sends each
        phone a test message. Token and ID may be left out to keep the saved ones."""
        old = notify.load_settings() or {}
        s = {"access_token": body.access_token or old.get("access_token"),
             "phone_number_id": body.phone_number_id or old.get("phone_number_id"),
             "recipients": body.recipients, "send_snapshot": body.send_snapshot,
             "template": body.template, "template_language": body.template_language or "en"}
        if not s["access_token"] or not s["phone_number_id"]:
            raise HTTPException(422, "Paste the Phone number ID and the access token from your Meta app.")
        same = old and (s["access_token"], s["phone_number_id"]) == (old["access_token"], old["phone_number_id"])
        try:
            s["business"] = old.get("business", "") if same else notify.check_business(s)
        except notify.SetupError as exc:
            raise HTTPException(422, str(exc)) from None
        notify.save_settings(s)
        phone_log(user, True)
        return {**notify.whatsapp_status(full=True), "results": notify.send_all(notify.TEST_TEXT, settings=s)}

    @app.post("/api/admin/whatsapp/test")
    def test_whatsapp(user: dict = Depends(admin_only)):
        if not notify.load_settings():
            raise HTTPException(409, "WhatsApp is not connected.")
        return {"results": notify.send_all(notify.TEST_TEXT)}

    @app.delete("/api/admin/whatsapp")
    def remove_whatsapp(user: dict = Depends(admin_only)):
        notify.WHATSAPP_PATH.unlink(missing_ok=True)
        phone_log(user, False)
        return {"configured": False}

    # ---------------------------------------------------------------- cameras
    cameras = Cameras(Path(data_dir), CONFIG_PATH, ACCESS_RECORDS_PATH)
    app.state.cameras = cameras

    def camera_log(kind: str, user: dict, cam: dict, **extra):
        store.append("maintenance.log", {"type": kind, "username": user["username"], "camera": cam["name"],
                                         "changed_at": datetime.now().isoformat(timespec="seconds"), **extra})

    def camera_call(fn):
        try:
            return fn()
        except KeyError as exc:
            raise HTTPException(404, exc.args[0] if exc.args else "Unknown camera") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from None

    def camera_fields(body: CameraIn, old: dict | None) -> dict:
        known = {z["id"] for z in config()["zones"]}
        if body.kind == "local":
            source = str(body.index)
        else:
            address = body.address.strip()
            keep = old and old["kind"] == "network" and (not address or "•••" in address)
            source = old["source"] if keep else address
            if not source:
                raise HTTPException(422, "Enter the camera's address (it starts with rtsp:// or http).")
        return {"name": body.name, "location": body.location, "kind": body.kind, "source": source,
                "zones": [z for z in body.zones if z in known], "show": body.show}

    @app.get("/api/cameras")
    def list_cameras(user: dict = Depends(current_user)):
        high = user["role"] in HIGH_RANKS
        return {"cameras": cameras.views(full=high), "canControl": high}

    @app.post("/api/cameras", status_code=201)
    def add_camera(body: CameraIn, user: dict = Depends(high_rank)):
        cam = camera_call(lambda: cameras.add(camera_fields(body, None)))
        camera_log("camera_added", user, cam)
        return cameras.view(cam, full=True)

    @app.put("/api/cameras/{cam_id}")
    def change_camera(cam_id: str, body: CameraIn, user: dict = Depends(high_rank)):
        old = camera_call(lambda: cameras.get(cam_id))
        cam = camera_call(lambda: cameras.update(cam_id, camera_fields(body, old), user["username"]))
        camera_log("camera_changed", user, cam)
        return cameras.view(cam, full=True)

    @app.delete("/api/cameras/{cam_id}")
    def remove_camera(cam_id: str, user: dict = Depends(high_rank)):
        cam = camera_call(lambda: cameras.remove(cam_id, user["username"]))
        store.drop_live(cam_id)
        camera_log("camera_removed", user, cam)
        return {"removed": cam_id}

    @app.get("/api/cameras/{cam_id}/frame")
    def camera_frame(cam_id: str, since: int = 0, user: dict = Depends(current_user)):
        """The camera's latest picture with people boxes and zones, for the video wall in Live
        Detection. 204 when there is nothing newer than `since` (X-Frame-Time of the last one).
        Asking for pictures tells the camera's detector that someone is watching."""
        camera_call(lambda: cameras.get(cam_id))
        store.want_live(cam_id)
        got = store.load_live(cam_id)
        if got is None:
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        t, jpeg = got
        age = max(0.0, round(time.time() - t / 1e9, 1))
        headers = {"X-Frame-Time": str(t), "X-Frame-Age": str(age), "Cache-Control": "no-store"}
        if t <= since:
            return Response(status_code=204, headers=headers)
        return Response(jpeg, media_type="image/jpeg", headers=headers)

    @app.post("/api/cameras/{cam_id}/start")
    def start_camera(cam_id: str, user: dict = Depends(high_rank)):
        cam = camera_call(lambda: cameras.start(cam_id, user["username"]))
        camera_log("camera_started", user, cam)
        return cameras.view(cam, full=True)

    @app.post("/api/cameras/{cam_id}/stop")
    def stop_camera(cam_id: str, user: dict = Depends(high_rank)):
        cam = camera_call(lambda: cameras.stop(cam_id, user["username"]))
        store.drop_live(cam_id)
        camera_log("camera_stopped", user, cam)
        return cameras.view(cam, full=True)

    # ---------------------------------------------------------------- 📄 daily report
    def report_day(day: str | None) -> date:
        try:
            return date.fromisoformat(day) if day else date.today()
        except ValueError:
            raise HTTPException(422, "day must be a date like 2026-11-30") from None

    def daily_report(day: date) -> dict:
        return report.build(day, all_events(), store.read("maintenance.log"))

    def schedule_view(cfg: dict) -> dict:
        return {"enabled": False, "time": "07:00", **cfg.get("daily_report", {})}

    @app.get("/api/reports/daily")
    def get_daily_report(day: Optional[str] = None, user: dict = Depends(high_rank)):
        return {**daily_report(report_day(day)), "schedule": schedule_view(config()),
                "whatsapp": notify.load_settings() is not None}

    @app.get("/api/reports/daily/page", response_class=HTMLResponse)
    def daily_report_page(day: Optional[str] = None, user: dict = Depends(high_rank)):
        return HTMLResponse(report.page(daily_report(report_day(day))), headers={"Cache-Control": "private, no-store"})

    def send_report(day: date, by: str) -> list[dict]:
        results = notify.send_all(report.text(daily_report(day)))
        store.append("maintenance.log", {"type": "daily_report_sent", "username": by, "day": day.isoformat(),
                                         "changed_at": datetime.now().isoformat(timespec="seconds"),
                                         "sent": sum(r["ok"] for r in results)})
        return results

    @app.post("/api/reports/daily/send")
    def send_daily_report(day: Optional[str] = None, user: dict = Depends(high_rank)):
        if not notify.load_settings():
            raise HTTPException(409, "WhatsApp is not connected (Settings → Alerts).")
        return {"results": send_report(report_day(day), user["username"])}

    @app.put("/api/reports/schedule")
    def set_report_schedule(body: ReportScheduleIn, user: dict = Depends(high_rank)):
        with config_lock:
            cfg = config()
            cfg["daily_report"] = {"enabled": body.enabled, "time": body.time}
            save_config(cfg)
        store.append("maintenance.log", {"type": "report_schedule_changed", "username": user["username"],
                                         "changed_at": datetime.now().isoformat(timespec="seconds"),
                                         "enabled": body.enabled, "time": body.time})
        return schedule_view(cfg)

    def report_due(now: datetime) -> date | None:
        """Yesterday's report, once, at the scheduled time (also after a restart later that day)."""
        sch = schedule_view(config())
        if not sch["enabled"] or now.strftime("%H:%M") < sch["time"]:
            return None
        yesterday = (now - timedelta(days=1)).date().isoformat()
        sent = any(m.get("type") == "daily_report_sent" and m.get("day") == yesterday and m.get("username") == "NexGuard"
                   for m in store.read("maintenance.log"))
        return None if sent else date.fromisoformat(yesterday)

    app.state.report_due = report_due

    # ---------------------------------------------------------------- 🗺 floor plan
    PLAN_TYPES = {b"\x89PNG": "image/png", b"\xff\xd8": "image/jpeg", b"RIFF": "image/webp"}
    plan_path = Path(data_dir) / "floorplan.img.enc"

    def plan_type(data: bytes) -> str | None:
        return next((t for magic, t in PLAN_TYPES.items() if data.startswith(magic)), None)

    @app.get("/api/floorplan")
    def get_floorplan(user: dict = Depends(current_user)):
        return {"markers": config().get("floor_plan", {}).get("markers", []), "image": plan_path.exists(),
                "canEdit": user["role"] in HIGH_RANKS}

    @app.get("/api/floorplan/image")
    def floorplan_image(user: dict = Depends(current_user)):
        try:
            data = store.fernet.decrypt(plan_path.read_bytes())
        except (OSError, InvalidToken):
            raise HTTPException(404, "No floor plan") from None
        return Response(data, media_type=plan_type(data) or "application/octet-stream", headers={"Cache-Control": "private, no-store"})

    @app.put("/api/floorplan/image")
    async def upload_floorplan(request: Request, user: dict = Depends(high_rank)):
        data = await request.body()
        if len(data) > 8 * 1024 * 1024:
            raise HTTPException(413, "The plan is too large (8 MB at most).")
        if not plan_type(data):
            raise HTTPException(422, "Upload the plan as a PNG, JPEG or WebP picture.")
        tmp = plan_path.with_name(plan_path.name + ".tmp")
        tmp.write_bytes(store.fernet.encrypt(data))
        os.replace(tmp, plan_path)
        store.append("maintenance.log", {"type": "floor_plan_changed", "username": user["username"],
                                         "changed_at": datetime.now().isoformat(timespec="seconds")})
        return {"image": True}

    @app.put("/api/floorplan")
    def save_floorplan(body: FloorPlanIn, user: dict = Depends(high_rank)):
        with config_lock:
            cfg = config()
            cfg["floor_plan"] = {"markers": [m.model_dump() for m in body.markers]}
            save_config(cfg)
        return {"markers": cfg["floor_plan"]["markers"], "image": plan_path.exists(), "canEdit": True}

    # ---------------------------------------------------------------- camera problems (for the report)
    camera_problems: dict[str, str] = {}

    def check_cameras():
        """Log each camera problem once when it starts (stopped unexpectedly, or no picture)."""
        for c in cameras.views(full=False):
            problem = c.get("message", "") if c["state"] == "failed" or (c["running"] and c.get("message")) else ""
            if problem and camera_problems.get(c["id"]) != problem:
                store.append("maintenance.log", {"type": "camera_problem", "username": "NexGuard", "camera": c["name"],
                                                 "message": problem, "changed_at": datetime.now().isoformat(timespec="seconds")})
            camera_problems[c["id"]] = problem

    app.state.check_cameras = check_cameras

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

    # ---------------------------------------------------------------- phone alerts (WhatsApp)
    def entry_jpeg(e: dict) -> bytes | None:
        ev = next((x for x in store.read("events.log") if x["event_id"] == e["id"]), None)
        return store.load_snapshot(ev["snapshot"]) if ev and ev.get("snapshot") else None

    app.state.phone_alerts = notify.PhoneAlerts(all_events, entry_jpeg, lambda: config().get("reminder_minutes", 5))

    def phone_alerts_loop():
        n = 0
        while True:
            try:
                if notify.load_settings():          # connected in Settings → Alerts
                    app.state.phone_alerts.check()
                if n % 15 == 0:                     # every 30 s: camera problems and the daily report
                    check_cameras()
                    due = report_due(datetime.now())
                    if due and notify.load_settings():
                        send_report(due, "NexGuard")
            except Exception as exc:                # never stop the server
                print("[whatsapp] error:", exc)
            n += 1
            time.sleep(2)

    if background:
        threading.Thread(target=phone_alerts_loop, daemon=True).start()
        threading.Thread(target=cameras.resume, daemon=True).start()   # cameras watched before a restart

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
    p.add_argument("--role", choices=list(ROLES), default="officer", help="chief = chief of security")
    a = p.parse_args()
    if a.add_user:
        return add_user(a.add_user, a.role)
    ensure_chief_account()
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
