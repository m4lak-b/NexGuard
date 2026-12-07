"""The shapes of the requests the dashboard sends to the API (checked by FastAPI / pydantic)."""
from __future__ import annotations

import base64
import binascii
import re
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from . import notify
from .secure_store import SAFE_ID


MAX_SNAPSHOT_BYTES = 2_000_000

# ======================================================================== API models
class Login(BaseModel):
    username: str = Field(max_length=80)
    password: str = Field(max_length=256)


class ProfileIn(BaseModel):            # a staff member's own profile (all optional)
    full_name: str = Field("", max_length=80)
    staff_id: str = Field("", max_length=40)
    badge_number: str = Field("", max_length=40)
    job_title: str = Field("", max_length=60)
    phone: str = Field("", max_length=30, pattern=r"^[0-9 +().-]*$")
    email: str = Field("", max_length=120, pattern=r"^$|^[^@\s]+@[^@\s]+\.[^@\s]+$")

    @field_validator("*", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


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
    direction: Optional[Literal["in", "out"]] = None   # doors: going in or coming out
    doorOpened: bool = False                           # doors: the camera saw the door open just before
    vanished: bool = False                             # doors: went through the doorway and out of sight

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
    work_time_allowed: bool = True              # older form of work_time_rule (on = "allowed")
    work_time_rule: Optional[Literal["allowed", "badge", "watched"]] = None   # during 👷 work time
    door_direction: Literal["in", "out", "both"] = "in"   # doors: report people going away from / towards the camera

    @model_validator(mode="after")
    def _door(self):
        if self.work_time_rule is None:
            self.work_time_rule = "allowed" if self.work_time_allowed else "watched"
        self.work_time_allowed = self.work_time_rule != "watched"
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
    mirror: Optional[bool] = None       # like FaceTime (a camera facing you); default: on for camera 1 only

    @field_validator("name", "location")
    @classmethod
    def _strip(cls, v):
        return v.strip()


class AutoDoorsIn(BaseModel):           # 🚪 Settings → Automatic doors
    enabled: bool = True
    camera_side: Literal["outside", "inside"] = "outside"   # where the camera films the door from
    report: Literal["both", "in", "out"] = "both"
    permitted_hours: list[list[str]] = []
    requires_access_record: bool = True
    work_time_rule: Literal["allowed", "badge", "watched"] = "allowed"
    rescan_minutes: float = Field(default=1, ge=1, le=24 * 60)

    @field_validator("permitted_hours")
    @classmethod
    def _hours(cls, v):
        if any(len(w) != 2 or not all(re.match(HHMM, t) for t in w) for w in v):
            raise ValueError("permitted hours must be pairs of HH:MM times")
        return v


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
