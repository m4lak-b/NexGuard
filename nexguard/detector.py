"""NexGuard camera detector.

Reads a video file, webcam, IP camera or public live webcam; detects HUMANS / ANIMALS /
VEHICLES with YOLO; tracks them; detects entries into restricted zones; asks the decision
engine for ONE recommendation; and stores each event (encrypted) for the dashboard.

    python -m nexguard.detector --source video.mp4 --start-time 2026-11-25T22:30:00
    python -m nexguard.detector --source 0 --show                          # webcam
    python -m nexguard.detector --source rtsp://user:pass@ip/stream        # IP camera
    python -m nexguard.detector --source "https://www.youtube.com/watch?v=…" --show --blur-people
    python -m nexguard.detector --source video.mp4 --draw-zone             # click to define a zone

The detector only RECOMMENDS. Officers decide in the dashboard (FR9).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .decision_engine import (
    RESPONSES, AccessRecords, EntryEvent, category_of, recommend, should_report_entry,
)
from .secure_store import DEFAULT_DATA_DIR, ROOT, SecureStore
from .clips import ClipRecorder
from .sources import open_reader, resolve_source

CONFIG_DIR = ROOT / "config"
EDGE_GRACE_SECONDS = 1.0   # people seen in the first second were already there, not walking in
# BGR. People are blue so their box stands out from the red zone outline in snapshots.
CATEGORY_COLORS = {"human": (250, 144, 46), "animal": (0, 170, 255), "vehicle": (230, 140, 30)}
RESPONSE_COLORS = {"Ignore": (120, 120, 120), "Notify": (0, 200, 255),
                   "Request Confirmation": (255, 160, 0), "Escalate": (0, 0, 255)}


@dataclass
class Detection:
    box: tuple            # x1, y1, x2, y2 in pixels
    cls_name: str         # COCO class name
    conf: float
    track_id: int


@dataclass
class TrackState:
    class_votes: Counter = field(default_factory=Counter)
    confidences: list = field(default_factory=list)
    inside_streak: dict = field(default_factory=lambda: defaultdict(int))
    inside_since: dict = field(default_factory=dict)   # zone -> elapsed s of the streak's first frame
    # zone -> elapsed s since the person has been outside. After an entry, a new entry is only
    # possible once they stayed outside for `reentry_seconds`: feet cut off by the image edge make
    # the box bottom jump across the zone edge, which used to report the same person again and again
    outside_since: dict = field(default_factory=dict)
    outside_seen: set = field(default_factory=set)
    reported_zones: set = field(default_factory=set)
    partial: bool = False
    last_seen: float = 0.0          # elapsed seconds; old tracks are forgotten (live streams run for days)
    last_anchor: tuple = (0.0, 0.0)
    last_height: float = 0.0
    # zone -> the reported event of this person, followed while they stay (time in zone and
    # the second snapshot). Moves with the history when the tracker gives the person a new ID.
    stays: dict = field(default_factory=dict)


@dataclass
class RecentAlert:
    """A recently reported entry used to prevent repeated alerts for one person."""
    zone_id: str
    category: str
    elapsed_s: float
    anchor: tuple[float, float]
    height: float
    track_id: int
    box: tuple


def entry_confirmed(streak: int, inside_for: float, cfg: dict) -> bool:
    """A crossing is confirmed after `confirm_frames` analysed frames inside the zone, or, when
    `confirm_seconds` is above 0, after 2 frames that span at least that long. The second rule
    helps when few frames are analysed per second (slow computer, live stream): someone walking
    through a doorway zone may be inside for only 2 analysed frames. 0 = always `confirm_frames`."""
    seconds = cfg.get("confirm_seconds", 0.1) or 0
    return (streak >= cfg["confirm_frames"]
            or (seconds > 0 and streak >= 2 and inside_for >= seconds - 1e-6))  # 5.8 - 5.7 < 0.1


# ---------------------------------------------------------------- geometry
def zone_to_pixels(polygon, w, h) -> np.ndarray:
    """Zones are stored as fractions (0–1) so they work at any resolution."""
    return np.array([[int(x * w), int(y * h)] for x, y in polygon], np.int32)


def anchor_point(box):
    """Bottom-centre of the box = where feet / wheels touch the ground."""
    x1, y1, x2, y2 = box
    return ((x1 + x2) / 2.0, y2)


def box_iou(a, b) -> float:
    """Intersection over union for detecting two tracker IDs on the same box."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    inter = max(0, min(ax2, bx2) - max(ax1, bx1)) * max(0, min(ay2, by2) - max(ay1, by1))
    area_a = max(0, ax2 - ax1) * max(0, ay2 - ay1)
    area_b = max(0, bx2 - bx1) * max(0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union else 0.0


def area_inside(box, polygon) -> float:
    """Area of the part of a box that lies inside a polygon: the polygon clipped to the box
    (Sutherland–Hodgman; also right for concave zones)."""
    x1, y1, x2, y2 = box
    pts = [(float(x), float(y)) for x, y in polygon]
    for side in (lambda p: p[0] - x1, lambda p: x2 - p[0], lambda p: p[1] - y1, lambda p: y2 - p[1]):
        out = []
        for i, a in enumerate(pts):
            b = pts[(i + 1) % len(pts)]
            da, db = side(a), side(b)
            if da >= 0:
                out.append(a)
            if (da >= 0) != (db >= 0):
                k = da / (da - db)
                out.append((a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k))
        pts = out
        if not pts:
            return 0.0
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1]))) / 2


def person_in_zone(box, zone_px: np.ndarray, overlap: float = 0.2) -> bool:
    """A person is in the zone when their feet (bottom-centre of the box) are, or when at least
    `overlap` of their box is (20% by default, `zone_overlap` in config.json). People close to a
    webcam have their feet out of the picture, and someone whose body covers part of the zone is in
    it as far as the camera can tell. Someone walking in front of a thin doorway floor strip covers
    less than that. 0 = feet only."""
    if cv2.pointPolygonTest(zone_px, anchor_point(box), False) >= 0:
        return True
    x1, y1, x2, y2 = box
    area = (x2 - x1) * (y2 - y1)
    return overlap > 0 and area > 0 and area_inside(box, zone_px.tolist()) >= overlap * area - 1e-6


# A door zone: the 4 corners of a door frame. Its two lowest corners are the threshold on the floor.
DOOR_BEYOND = 0.6    # feet up to this share of the door's height beyond the threshold: through the door
DOOR_FRONT = 0.1     # feet this little in front of the threshold: on it (boxes are not exact)
DOOR_TALLER = 1.3    # a person this much taller than the door is in front of it, closer to the camera


def door_frame(px):
    """(top-left, top-right, bottom-left, bottom-right) of a door drawn with 4 corners."""
    pts = sorted(((float(x), float(y)) for x, y in px), key=lambda p: p[1])
    (tl, tr), (bl, br) = sorted(pts[:2]), sorted(pts[2:])
    return tl, tr, bl, br


def _x_at(a, b, y):
    return a[0] if b[1] == a[1] else a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1])


def person_in_door(box, px) -> bool:
    """A person is in a door when they stand in its opening: feet on the threshold or just beyond
    it (going through), between the door posts, at the size of a person at the door. Someone
    walking past in front of the door has their feet lower in the picture (closer to the camera)
    and looks taller than the door, so they are not in it."""
    tl, tr, bl, br = door_frame(px)
    door_h = ((bl[1] - tl[1]) + (br[1] - tr[1])) / 2
    if door_h <= 0 or len(px) != 4:
        return False
    x1, y1, x2, y2 = box
    ax, ay = anchor_point(box)
    k = min(1.0, max(0.0, (ax - bl[0]) / (br[0] - bl[0]))) if br[0] != bl[0] else 0.5
    threshold_y = bl[1] + (br[1] - bl[1]) * k
    if not threshold_y - DOOR_BEYOND * door_h <= ay <= threshold_y + DOOR_FRONT * door_h:
        return False
    left, right = _x_at(tl, bl, ay), _x_at(tr, br, ay)
    if not left <= ax <= right or (y2 - y1) > DOOR_TALLER * door_h:
        return False
    return max(0.0, min(x2, right) - max(x1, left)) >= 0.5 * (x2 - x1)


def in_zone(box, z: dict, overlap: float = 0.2) -> bool:
    """Area zones (on the floor) and door zones (a door frame no one should go through)."""
    return person_in_door(box, z["_px"]) if z.get("kind") == "door" else person_in_zone(box, z["_px"], overlap)


def draw_door(draw, px, color=(0, 0, 255)):
    """A door: posts and top in a thin line, the threshold in a thick one."""
    tl, tr, bl, br = [tuple(int(v) for v in p) for p in door_frame(px)]
    cv2.polylines(draw, [np.array([bl, tl, tr, br], np.int32)], False, color, 2)
    cv2.line(draw, bl, br, color, 5)


def is_partial(box, w, h, margin=4) -> bool:
    x1, y1, x2, y2 = box
    return x1 <= margin or y1 <= margin or x2 >= w - margin or y2 >= h - margin


def blur_region(frame, box):
    x1, y1, x2, y2 = [int(v) for v in box]
    x1, y1 = max(0, x1), max(0, y1)
    roi = frame[y1:y2, x1:x2]
    if roi.size:
        k = max(15, (min(roi.shape[:2]) // 3) | 1)
        frame[y1:y2, x1:x2] = cv2.GaussianBlur(roi, (k, k), 0)


# ---------------------------------------------------------------- YOLO wrapper
class YoloTracker:
    """YOLO11 + ByteTrack. `imgsz` above 640 helps with small, distant people on wide webcams."""

    def __init__(self, model_name: str, conf: float, imgsz: int = 640):
        from ultralytics import YOLO          # imported here so tests don't need it
        self.model = YOLO(model_name)
        self.conf, self.imgsz = conf, imgsz
        # Only people matter for restricted zones (animals and vehicles are never reported), so
        # the AI looks for nothing else. The phone class is kept only so the false-positive
        # suppression below can remove a phone-sized box that duplicates a person's box.
        self.wanted = [i for i, n in self.model.names.items()
                       if category_of(n) == "human" or n == "cell phone"]

    def __call__(self, frame) -> list[Detection]:
        res = self.model.track(frame, persist=True, classes=self.wanted, conf=self.conf,
                               imgsz=self.imgsz, tracker="bytetrack.yaml", verbose=False)[0]
        if res.boxes is None or res.boxes.id is None:
            return []
        detections = [Detection(tuple(b), self.model.names[int(c)], float(p), int(t))
                      for b, c, p, t in zip(res.boxes.xyxy.tolist(), res.boxes.cls.tolist(),
                                            res.boxes.conf.tolist(), res.boxes.id.int().tolist())]
        return suppress_phone_person_false_positives(detections)


def suppress_phone_person_false_positives(detections: list[Detection]) -> list[Detection]:
    """Drop phone detections and person boxes almost entirely duplicated by a phone."""
    phones = [d for d in detections if d.cls_name == "cell phone"]

    def duplicates_phone(person: Detection) -> bool:
        x1, y1, x2, y2 = person.box
        person_area = max(0, x2 - x1) * max(0, y2 - y1)
        if not person_area:
            return False
        for phone in phones:
            if phone.conf < person.conf * 0.8:
                continue
            px1, py1, px2, py2 = phone.box
            phone_area = max(0, px2 - px1) * max(0, py2 - py1)
            overlap = max(0, min(x2, px2) - max(x1, px1)) * max(0, min(y2, py2) - max(y1, py1))
            if phone_area >= person_area * 0.8 and overlap >= person_area * 0.8:
                return True
        return False

    return [d for d in detections
            if d.cls_name != "cell phone"
            and not (d.cls_name == "person" and duplicates_phone(d))]


# ---------------------------------------------------------------- pipeline
class Pipeline:
    """Turns tracked detections into confirmed zone entries and recommendations.

    warmup_seconds: people already inside a zone during the first seconds of a live stream
                    are treated as background and not reported (0 = report them too; they are
                    marked "first seen already inside the zone").
    dedupe_seconds: if the tracker loses an object and gives it a new ID, an entry of the same
                    category at the same spot within this time is not reported twice.
    alert_cooldown_seconds: after an alert, the same tracked person in the same zone does not
                    create another alert for this long. A short nearby fallback covers a tracker
                    ID change without merging people visible at the same time.
    forget_seconds: tracks not seen for this long are dropped, so memory stays flat on a
                    stream that runs for days.
    handoff_seconds: when the tracker gives a person a new ID (lost behind someone, or between
                    two analysed frames), the new ID continues the history of a person lost
                    within this time nearby. Without this, a person whose ID changes while
                    crossing the zone edge looks "already inside" and is never reported.
    """

    def __init__(self, cfg: dict, records: AccessRecords, store: SecureStore | None = None,
                 warmup_seconds: float = 0.0, dedupe_seconds: float = 3.0,
                 blur_people: bool = False, run_tag: str | None = None,
                 on_event: Callable[[EntryEvent], None] | None = None,
                 forget_seconds: float = 60.0, handoff_seconds: float = 1.5,
                 camera: str = "", zone_ids: list[str] | None = None):
        self.cfg, self.records, self.store = cfg, records, store
        self.camera = camera                  # the camera's name, shown with its events
        self.zone_ids = set(zone_ids or [])   # the zones this camera watches (empty: all)
        self.warmup, self.dedupe, self.blur = warmup_seconds, dedupe_seconds, blur_people
        self.forget, self._next_prune = forget_seconds, forget_seconds
        self.handoff = handoff_seconds
        self.run_tag = run_tag or datetime.now().strftime("%Y%m%d-%H%M%S")
        self.on_event = on_event
        self.tracks: dict[int, TrackState] = defaultdict(TrackState)
        self.recent: list[RecentAlert] = []
        self.n_events, self.counts, self.ignored_background = 0, Counter(), 0
        self.suppressed_duplicates = 0
        self.banners: list = []
        self.size = None
        self.zones: list[dict] = []

    def set_config(self, cfg: dict):
        """Apply new settings. Raises (and keeps the old settings) if they are incomplete."""
        missing = [k for k in ("confirm_frames", "uncertain_confidence", "badge_window_seconds", "zones")
                   if k not in cfg]
        if missing:
            raise KeyError(f"missing setting(s): {', '.join(missing)}")
        zones = self._zones_in_pixels(cfg, *self.size) if self.size else None
        self.cfg = cfg
        if zones is not None:
            self.zones = zones

    def _zones_in_pixels(self, cfg, w, h) -> list[dict]:
        chosen = [z for z in cfg["zones"] if z.get("id") in self.zone_ids]
        # a camera whose chosen zones were all deleted watches every zone rather than none
        zones = [{**z, "_px": zone_to_pixels(z["polygon"], w, h)} for z in (chosen or cfg["zones"])]
        for z in zones:
            if len(z["_px"]) < 3 or not z.get("id") or not z.get("name"):
                raise ValueError(f"zone {z.get('id')!r} needs an id, a name and at least 3 corners")
        return zones

    def _pixel_zones(self, w, h):
        self.size = (w, h)
        self.zones = self._zones_in_pixels(self.cfg, w, h)

    def _prune_tracks(self, now: float):
        """Forget tracks that have not been seen for `forget` seconds (checked once a second)."""
        if now < self._next_prune:
            return
        self._next_prune = now + 1.0
        for tid in [t for t, st in self.tracks.items() if now - st.last_seen > self.forget]:
            del self.tracks[tid]

    def _handoff(self, d: Detection, now: float, active_ids: set) -> None:
        """Give a new track ID the history of the nearest person lost a moment ago, if any.
        Only tracks that are NOT visible in this frame qualify, so two people walking in
        together are never merged (tailgating is still caught)."""
        ax, ay = anchor_point(d.box)
        height = d.box[3] - d.box[1]
        cat = category_of(d.cls_name)
        best, best_dist = None, math.inf
        for tid, st in self.tracks.items():
            gone = now - st.last_seen
            if tid in active_ids or gone > self.handoff or not st.class_votes:
                continue
            if category_of(st.class_votes.most_common(1)[0][0]) != cat:
                continue
            # a walking person moves roughly one body height per second
            gate = max(height, st.last_height) * (0.5 + gone)
            dist = math.hypot(ax - st.last_anchor[0], ay - st.last_anchor[1])
            if dist < gate and dist < best_dist:
                best, best_dist = tid, dist
        if best is not None:
            self.tracks[d.track_id] = self.tracks.pop(best)

    def _duplicate(self, zone_id: str, cat: str, d: Detection, t: float, w: int,
                   active_ids: set[int]) -> bool:
        """True when this is a repeat alert for the same person in the same zone.

        A stable tracker ID gives the reliable five-minute cooldown. If ByteTrack gives a nearby
        person a new ID, a short location and size match prevents alert bursts. A track that is
        still visible never suppresses another track, so people entering together each alert.
        """
        cooldown = max(0.0, float(self.cfg.get("alert_cooldown_seconds", 300)))
        keep_for = max(self.dedupe, cooldown)
        self.recent = [r for r in self.recent if t - r.elapsed_s <= keep_for]
        x, y = anchor_point(d.box)
        height = max(1.0, d.box[3] - d.box[1])
        for r in self.recent:
            if r.zone_id != zone_id or r.category != cat:
                continue
            age = t - r.elapsed_s
            if r.track_id == d.track_id and age <= cooldown:
                return True
            if r.track_id in active_ids:
                # A tracker can occasionally emit two IDs for nearly identical boxes in one
                # frame. This is one person, unlike two side-by-side people entering together.
                if age <= 1.0 and box_iou(r.box, d.box) >= 0.8:
                    return True
                continue
            distance = math.hypot(r.anchor[0] - x, r.anchor[1] - y)
            similar_height = min(height, r.height) / max(height, r.height) >= 0.6
            if age <= self.dedupe and distance < 0.08 * w:
                return True
            if age <= cooldown and similar_height and distance < max(0.08 * w, 0.75 * max(height, r.height)):
                return True
        return False

    def process(self, frame, ts: datetime, elapsed_s: float, detections: list[Detection]):
        """Return (new events, annotated frame)."""
        h, w = frame.shape[:2]
        if self.size != (w, h):
            self._pixel_zones(w, h)
        clean, draw = frame.copy(), frame
        cfg, new_events = self.cfg, []
        in_warmup = elapsed_s < self.warmup

        if self.zones:                                # one tinted overlay for all zones
            overlay = draw.copy()
            for z in self.zones:                      # one call each: overlapping zones stay filled
                cv2.fillPoly(overlay, [z["_px"]], (0, 0, 255))
            cv2.addWeighted(overlay, 0.15, draw, 0.85, 0, draw)
        for z in self.zones:
            if z.get("kind") == "door":
                draw_door(draw, z["_px"])
            else:
                cv2.polylines(draw, [z["_px"]], True, (0, 0, 255), 2)
            cv2.putText(draw, ("DOOR: " if z.get("kind") == "door" else "") + z["name"], tuple(z["_px"][0] + [5, 20]),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)

        frame_counts = Counter()
        active_ids = {d.track_id for d in detections}
        self._prune_tracks(elapsed_s)
        humans = []
        for d in detections:                 # 1. update every track and blur everyone first, so
            new = d.track_id not in self.tracks   # a snapshot never shows a person not yet blurred
            if new:
                self._handoff(d, elapsed_s, active_ids)
            st = self.tracks[d.track_id]
            if (new and not st.class_votes and elapsed_s >= max(self.warmup, EDGE_GRACE_SECONDS)
                    and is_partial(d.box, w, h)):
                # came into view at the image edge: they were outside the picture, so they walked in
                # rather than being "first seen inside" (a zone drawn up to the edge). Not for people
                # already in view when monitoring starts.
                st.outside_seen.update(z["id"] for z in self.zones)
            st.last_seen = elapsed_s
            st.last_anchor, st.last_height = anchor_point(d.box), d.box[3] - d.box[1]
            st.class_votes[d.cls_name] += 1
            st.confidences = (st.confidences + [d.conf])[-30:]
            st.partial = is_partial(d.box, w, h)
            stable = st.class_votes.most_common(1)[0][0]          # majority vote over frames
            cat = category_of(stable)
            if cat != "human":
                continue
            humans.append((d, st, stable, cat))
            if self.blur:
                blur_region(draw, d.box)
                blur_region(clean, d.box)

        overlap = cfg.get("zone_overlap", 0.2)
        for d, st, stable, cat in humans:    # 2. zone entries
            frame_counts[cat] += 1
            ax, ay = anchor_point(d.box)
            for z in self.zones:
                if not in_zone(d.box, z, overlap):
                    st.outside_seen.add(z["id"])
                    st.inside_streak[z["id"]] = 0
                    since = st.outside_since.setdefault(z["id"], elapsed_s)
                    if elapsed_s - since >= cfg.get("reentry_seconds", 2.0):
                        st.reported_zones.discard(z["id"])        # really left: a new entry may be reported
                        if z["id"] in st.stays:                   # still in view: the second picture shows them leaving
                            self._end_stay(st, z["id"], "left", clean_shot=(clean, z, d, stable, cat))
                    continue
                st.outside_since.pop(z["id"], None)
                if z["id"] in st.stays:
                    self._still_inside(st.stays[z["id"]], z, d, stable, cat, elapsed_s, clean)
                if in_warmup and z["id"] not in st.outside_seen and z["id"] not in st.reported_zones:
                    st.reported_zones.add(z["id"])                # already there during warm-up: background
                    self.ignored_background += 1
                # everyone else in the zone is reported once, also people first seen inside (the model
                # only noticed them there): the event says so, and an officer checks it (R1)
                if st.inside_streak[z["id"]] == 0:
                    st.inside_since[z["id"]] = elapsed_s
                st.inside_streak[z["id"]] += 1
                if z["id"] in st.reported_zones or not entry_confirmed(
                        st.inside_streak[z["id"]], elapsed_s - st.inside_since[z["id"]], cfg):
                    continue
                st.reported_zones.add(z["id"])
                if not should_report_entry(cat, ts, z, self.records, cfg):
                    continue
                if self._duplicate(z["id"], cat, d, elapsed_s, w, active_ids):
                    self.suppressed_duplicates += 1
                    continue
                self.recent.append(RecentAlert(z["id"], cat, elapsed_s, (ax, ay),
                                               max(1.0, d.box[3] - d.box[1]), d.track_id, d.box))
                ev = self._make_event(z, d, st, stable, cat, ts, clean)
                new_events.append(ev)
                if self.store:
                    st.stays[z["id"]] = {"event_id": ev.event_id, "entered": st.inside_since[z["id"]],
                                         "last_inside": elapsed_s, "shot2": False, "written": -1.0}

            color = CATEGORY_COLORS[cat]
            x1, y1, x2, y2 = [int(v) for v in d.box]
            cv2.rectangle(draw, (x1, y1), (x2, y2), color, 2)
            label = f"#{d.track_id} {cat}:{stable} {d.conf:.2f}"
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            cv2.rectangle(draw, (x1, y1 - th - 6), (x1 + tw + 4, y1), color, -1)
            cv2.putText(draw, label, (x1 + 2, y1 - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
            cv2.circle(draw, (int(ax), int(ay)), 4, color, -1)

        for st in self.tracks.values():          # out of sight for a while: they left
            if st.stays and elapsed_s - st.last_seen >= max(2.0, cfg.get("reentry_seconds", 2.0)):
                for zid in list(st.stays):
                    self._end_stay(st, zid, "left")

        hud = (f"{ts:%Y-%m-%d %H:%M:%S}  humans:{frame_counts['human']}"
               + ("  [warm-up]" if in_warmup else ""))
        cv2.rectangle(draw, (0, 0), (w, 28), (0, 0, 0), -1)
        cv2.putText(draw, hud, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
        y = 60
        for i, (text, color, left) in enumerate(self.banners):
            cv2.putText(draw, text, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2)
            self.banners[i] = (text, color, left - 1)
            y += 32
        self.banners = [b for b in self.banners if b[2] > 0]
        return new_events, draw

    # ------------------------------------------------------------ time in zone
    STAY_WRITE_EVERY = 5.0                      # seconds between time-in-zone updates

    def _still_inside(self, f: dict, z, d, stable, cat, elapsed_s: float, clean):
        f["last_inside"] = elapsed_s
        stay = elapsed_s - f["entered"]
        shot = None
        if not f["shot2"] and stay >= self.cfg.get("second_snapshot_seconds", 2):
            f["shot2"] = True
            shot = self._evidence_jpeg(clean, z, d, stable, cat, d.conf)
        limit = self.cfg.get("stay_escalate_seconds", 60) or math.inf
        if shot or stay - f["written"] >= self.STAY_WRITE_EVERY or (f["written"] < limit <= stay):
            f["written"] = stay
            self.store.record_stay(f["event_id"], stay, "inside", shot)

    def _end_stay(self, st: TrackState, zone_id: str, state: str, clean_shot=None):
        f = st.stays.pop(zone_id)
        shot = None
        if clean_shot and not f["shot2"]:
            shot = self._evidence_jpeg(*clean_shot, clean_shot[2].conf)
        self.store.record_stay(f["event_id"], f["last_inside"] - f["entered"], state, shot)

    def finish(self):
        """Monitoring ends: people still inside get their time so far ("stopped")."""
        for st in self.tracks.values():
            for zid in list(st.stays):
                self._end_stay(st, zid, "stopped")

    def _evidence_jpeg(self, clean, z, d, stable, cat, conf) -> bytes | None:
        """Snapshot: the frame (people already blurred if asked) with the zone and the person's box."""
        snap = clean.copy()
        x1, y1, x2, y2 = [int(v) for v in d.box]
        if z.get("kind") == "door":
            draw_door(snap, z["_px"])
        else:
            cv2.polylines(snap, [z["_px"]], True, (0, 0, 255), 2)
        cv2.putText(snap, ("DOOR: " if z.get("kind") == "door" else "") + z["name"], tuple(z["_px"][0] + [5, 20]), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
        color = CATEGORY_COLORS[cat]
        cv2.rectangle(snap, (x1, y1), (x2, y2), color, 3)
        # label above the box, or inside it when the box touches the top of the image
        label = f"#{d.track_id} {stable} {conf:.0%}"
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
        top = y1 - th - 8 if y1 >= th + 8 else max(0, y1)
        cv2.rectangle(snap, (x1, top), (x1 + tw + 8, top + th + 8), color, -1)
        cv2.putText(snap, label, (x1 + 4, top + th + 3), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
        ok, jpg = cv2.imencode(".jpg", snap, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return jpg.tobytes() if ok else None

    def _make_event(self, z, d, st, stable, cat, ts, clean) -> EntryEvent:
        t0 = time.perf_counter()
        self.n_events += 1
        ev = EntryEvent(event_id=f"EVT-{self.run_tag}-{self.n_events:03d}", zone_id=z["id"],
                        zone_name=z["name"], track_id=d.track_id, category=cat,
                        detected_class=stable, timestamp=ts.isoformat(timespec="seconds"),
                        mean_confidence=round(float(np.mean(st.confidences)), 3),
                        partially_visible=st.partial, appeared_inside=z["id"] not in st.outside_seen)
        ev.recommendation, ev.reason, ev.evidence = recommend(ev, z, self.records, self.cfg)
        assert ev.recommendation in RESPONSES
        if self.store:
            jpg = self._evidence_jpeg(clean, z, d, stable, cat, ev.mean_confidence)
            ev.snapshot = self.store.save_snapshot(ev.event_id, jpg) if jpg else ""
        ev.recorded_at = datetime.now().isoformat(timespec="seconds")
        ev.camera = self.camera
        ev.latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        if self.store:
            self.store.append("events.log", asdict(ev))
        self.counts[ev.recommendation] += 1
        self.banners.append((f"{ev.recommendation}: {cat} in {z['name']}",
                             RESPONSE_COLORS[ev.recommendation], 75))
        if self.on_event:
            self.on_event(ev)
        return ev


# ---------------------------------------------------------------- zone tool
def wants_mirror(src, choice: str = "auto") -> bool:
    """Mirror view, as in the browser: a computer's own camera (a webcam index such as 0) is
    flipped like a mirror, so your right hand is on the right of the picture. Security cameras
    (RTSP/HTTP streams) and video files are used as filmed. `choice`: auto | on | off."""
    if choice in ("on", "off"):
        return choice == "on"
    return isinstance(src.target, int)


def draw_zone(source, mirror: str = "auto"):
    src = resolve_source(source)
    reader = open_reader(src)
    ok, frame = reader.read(timeout=20)
    reader.release()
    if not ok:
        sys.exit("Could not read a frame from the source.")
    if wants_mirror(src, mirror):                # the zone is drawn on the picture the detector analyses
        frame = cv2.flip(frame, 1)
    h, w = frame.shape[:2]
    pts = []

    def on_click(evt, x, y, *_):
        if evt == cv2.EVENT_LBUTTONDOWN:
            pts.append((x, y))

    cv2.namedWindow("Draw zone")
    cv2.setMouseCallback("Draw zone", on_click)
    print("Left-click the zone corners. ENTER = done, ESC = cancel.")
    while True:
        view = frame.copy()
        if pts:
            cv2.polylines(view, [np.array(pts)], len(pts) > 2, (0, 0, 255), 2)
        cv2.imshow("Draw zone", view)
        k = cv2.waitKey(20)
        if k == 13 and len(pts) >= 3:
            break
        if k == 27:
            return
    cv2.destroyAllWindows()
    print("\nPaste this into config/config.json -> zones[...].polygon (or use the dashboard's Settings page):\n")
    print(json.dumps([[round(x / w, 3), round(y / h, 3)] for x, y in pts]))


# ---------------------------------------------------------------- main loop
def load_records(path: str | None) -> AccessRecords:
    if path and Path(path).exists():
        return AccessRecords(json.loads(Path(path).read_text(encoding="utf-8")))
    return AccessRecords(None)                     # access system unavailable


def open_video_writer(path: str, fps: float, size: tuple, log: Callable[[str], None] = print):
    """Video writer in a format browsers can play, so a saved clip can be uploaded to the
    dashboard: VP8 for .webm, H.264 for other names. If this OpenCV has no H.264 encoder
    (some Linux / Windows builds), fall back to MPEG-4 Part 2, which only desktop players open."""
    webm = str(path).lower().endswith(".webm")
    for codec in (["VP80", "VP90"] if webm else ["avc1", "mp4v"]):
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*codec), fps, size)
        if writer.isOpened():
            if codec == "mp4v":
                log("[video] H.264 is not available in this OpenCV: the saved video plays in VLC but "
                    "not in browsers. Try a .webm file name for a browser-friendly video.")
            return writer
        writer.release()
    raise SystemExit(f"Cannot write the video file {path}"
                     + (": this OpenCV has no WebM encoder, use an .mp4 file name." if webm else "."))


class LiveFeed:
    """The camera's latest annotated picture for the dashboard's video wall (encrypted, only the
    last one is kept). Written a few times per second, and only while someone is watching it."""

    def __init__(self, store: SecureStore, cam_id: str, fps: float = 5.0, width: int = 960):
        self.store, self.cam_id, self.every, self.width = store, cam_id, 1.0 / fps, width
        self._checked = self._last = -1e9
        self._wanted = False

    def offer(self, frame, now: float | None = None):
        now = time.monotonic() if now is None else now
        if now - self._checked >= 1.0:              # is anyone watching? (checked once a second)
            self._checked, self._wanted = now, self.store.live_wanted(self.cam_id)
        if not self._wanted or now - self._last < self.every:
            return False
        self._last = now
        h, w = frame.shape[:2]
        if w > self.width:
            frame = cv2.resize(frame, (self.width, round(h * self.width / w)), interpolation=cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 72])
        if ok:
            try:
                self.store.save_live(self.cam_id, jpg.tobytes())
            except OSError:
                return False
        return bool(ok)

    def close(self):
        try:
            self.store.drop_live(self.cam_id)
        except (OSError, ValueError):
            pass


class FileWatcher:
    """Reports files whose modification time changed. Checks at most every `interval` seconds
    of wall-clock time, so changes apply within seconds whatever the frame rate."""

    def __init__(self, paths: list[Path], interval: float = 2.0, clock: Callable[[], float] = time.monotonic):
        self.paths, self.interval, self.clock = list(paths), interval, clock
        self._mtimes = {p: self._mtime(p) for p in self.paths}
        self._next = clock() + interval

    @staticmethod
    def _mtime(p: Path):
        try:
            return p.stat().st_mtime_ns
        except OSError:
            return None

    def changed(self) -> list[Path]:
        now = self.clock()
        if now < self._next:
            return []
        self._next = now + self.interval
        out = []
        for p in self.paths:
            m = self._mtime(p)
            if m != self._mtimes[p]:
                self._mtimes[p] = m
                out.append(p)
        return out


def reload_changed(watcher: FileWatcher, pipe: Pipeline, cfg_path: Path, log: Callable[[str], None] = print):
    """Apply edited zone settings / access records to a running pipeline. A broken file (for
    example half-edited by hand) is reported and the previous settings stay in use."""
    for p in watcher.changed():
        try:
            if p == cfg_path:
                pipe.set_config(json.loads(p.read_text(encoding="utf-8")))
                log("[config] zones reloaded")
            else:
                pipe.records = load_records(str(p))
                log("[config] access records reloaded" if pipe.records.available
                    else "[config] access records file missing: authorization cannot be checked")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log(f"[config] {p.name} NOT reloaded ({exc.__class__.__name__}: {exc}); "
                "keeping the previous settings")


def run(args):
    cfg_path = Path(args.config)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    model_name = args.model or cfg.get("model", "yolo11n.pt")
    imgsz = args.imgsz or cfg.get("imgsz", 640)
    src = resolve_source(args.source)
    reader = open_reader(src)
    live = src.live
    mirror = wants_mirror(src, args.mirror)
    warmup = args.warmup if args.warmup is not None else (cfg.get("warmup_seconds", 0) if live else 0)
    start = datetime.fromisoformat(args.start_time) if (args.start_time and not live) else datetime.now()

    store = SecureStore(args.data)
    detect = YoloTracker(model_name, cfg["detection_confidence"], imgsz)
    camera_id, camera_name = getattr(args, "camera_id", None), getattr(args, "camera_name", None) or ""
    zone_ids = [z for z in (getattr(args, "zones", None) or "").split(",") if z]
    run_tag = f"{camera_id}-{datetime.now():%Y%m%d-%H%M%S}" if camera_id else None   # unique per camera
    pipe = Pipeline(cfg, load_records(args.access_records), store, warmup_seconds=warmup,
                    dedupe_seconds=cfg.get("dedupe_seconds", 3), blur_people=args.blur_people,
                    run_tag=run_tag, camera=camera_name, zone_ids=zone_ids,
                    on_event=lambda ev: recorder.start(ev.event_id, clock["t"]) or print(
                        f"{'[ALERT]' if ev.recommendation in ('Notify', 'Escalate') else '[event]'} "
                        f"{ev.event_id} {ev.timestamp} {ev.category}/{ev.detected_class} -> "
                        f"{ev.recommendation}: {ev.reason}", flush=True))
    writer = None
    live_feed = LiveFeed(store, camera_id) if camera_id else None    # video wall in the dashboard
    clock = {"t": 0.0}                                                  # video time, for the event clips
    recorder = ClipRecorder(store.save_clip)
    print(f"NexGuard detector: {'LIVE' if live else 'file'} source, model {model_name}, imgsz {imgsz}"
          + (", mirror view" if mirror else "")
          + (f", warm-up {warmup:.0f} s" if warmup else ""), flush=True)

    t_start, frame_idx, last_status = time.time(), 0, time.time()
    watcher = FileWatcher([cfg_path] + ([Path(args.access_records)] if args.access_records else []))
    try:
        while True:
            if args.duration and time.time() - t_start > args.duration:
                break
            ok, frame = reader.read(timeout=10)
            if not ok:
                if live:
                    continue                       # reader is reconnecting
                break
            if mirror:                             # built-in camera: like a mirror (right hand on the right)
                frame = cv2.flip(frame, 1)
            if live:
                ts, elapsed = datetime.now(), time.time() - t_start
            else:
                elapsed = frame_idx / reader.fps
                ts = start + timedelta(seconds=elapsed)

            # admin changes to zones / access records apply without a restart
            reload_changed(watcher, pipe, cfg_path, log=lambda m: print(m, flush=True))

            clock["t"] = elapsed
            _, annotated = pipe.process(frame, ts, elapsed, detect(frame))
            recorder.add(annotated, elapsed)                # 5 s before and 10 s after each event
            if live_feed:
                live_feed.offer(annotated)
            if args.save_video:
                if writer is None:
                    h, w = annotated.shape[:2]
                    writer = open_video_writer(args.save_video, reader.fps, (w, h))
                writer.write(annotated)
            if args.show:
                cv2.imshow(f"NexGuard - {camera_name}" if camera_name else "NexGuard", annotated)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
            frame_idx += 1
            if live and time.time() - last_status > 30:
                last_status = time.time()
                print(f"[status] {frame_idx / (time.time() - t_start):.1f} frames/s analysed, "
                      f"{pipe.n_events} events, {reader.reconnects} reconnects", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        pipe.finish()
        recorder.finish_all()
        if live_feed:
            live_feed.close()
        reader.release()
        if writer:
            writer.release()
        if args.show:
            cv2.destroyAllWindows()
    notes = []
    if pipe.ignored_background:
        notes.append(f"{pipe.ignored_background} objects ignored as already present")
    if pipe.suppressed_duplicates:
        notes.append(f"{pipe.suppressed_duplicates} duplicate alert(s) suppressed")
    extra = f", {', '.join(notes)}" if notes else ""
    print(f"\nDone. {frame_idx} frames, {pipe.n_events} entry events {dict(pipe.counts)}{extra}. "
          f"Events stored (encrypted) in '{args.data}'.")


def main():
    p = argparse.ArgumentParser(description="NexGuard restricted-area detector")
    p.add_argument("--source", required=True,
                   help="video file, webcam index (0), RTSP/HLS URL, or a public live-webcam page (YouTube…)")
    p.add_argument("--config", default=str(CONFIG_DIR / "config.json"))
    p.add_argument("--access-records", default=str(CONFIG_DIR / "access_records.json"),
                   help="access-control log (JSON). Missing file = access system unavailable")
    p.add_argument("--data", default=str(DEFAULT_DATA_DIR), help="where encrypted events are stored")
    p.add_argument("--start-time", help="clock time of a recorded video's first frame, e.g. 2026-11-25T22:30:00")
    p.add_argument("--model", help="YOLO model: yolo11n.pt (fast) · yolo11s.pt · yolo11m.pt (more accurate)")
    p.add_argument("--imgsz", type=int, help="analysis resolution, e.g. 960 or 1280 for wide outdoor webcams")
    p.add_argument("--warmup", type=float, help="seconds; people already in a zone at start are ignored "
                   "(default: warmup_seconds in config.json, 0 = report them)")
    p.add_argument("--duration", type=float, help="stop after this many seconds")
    p.add_argument("--show", action="store_true", help="show a live window (press q to stop)")
    p.add_argument("--save-video", help="also save an annotated video (NOT encrypted): .mp4 (H.264) or .webm, both play in browsers")
    p.add_argument("--blur-people", action="store_true", help="blur people in snapshots and video")
    p.add_argument("--draw-zone", action="store_true", help="click on the first frame to create a zone")
    p.add_argument("--mirror", choices=["auto", "on", "off"], default="auto",
                   help="flip left/right like a mirror. auto (default): on for this computer's camera "
                        "(--source 0), off for security cameras and video files")
    p.add_argument("--camera-id", help="camera id from the Cameras page (makes event ids unique per camera)")
    p.add_argument("--camera-name", help="camera name shown with its events, e.g. 'Server room door'")
    p.add_argument("--zones", help="comma-separated zone ids this camera watches (default: all zones)")
    args = p.parse_args()
    draw_zone(args.source, args.mirror) if args.draw_zone else run(args)


if __name__ == "__main__":
    main()
