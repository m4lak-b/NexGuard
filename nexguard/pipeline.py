"""The pipeline: tracked people → confirmed zone entries and door passages → one recommendation → event."""
from __future__ import annotations

import math
import time
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime
from typing import Callable

import cv2
import numpy as np

from .decision_engine import RESPONSES, AccessRecords, EntryEvent, category_of, recommend, should_report_entry
from .secure_store import SecureStore
from .doors import DoorLearner, DoorState, auto_door_settings, passage_name
from .tracking import (EDGE_GRACE_SECONDS, CATEGORY_COLORS, RESPONSE_COLORS, Detection, TrackState,
                       RecentAlert, entry_confirmed)
from .geometry import (zone_to_pixels, anchor_point, box_iou, person_in_zone, DOOR_GONE_SECONDS,
                       door_position, door_step, draw_door, is_partial, blur_region)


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
        self.auto_doors: list[dict] = []      # doors found by the AI in this camera's picture (doors.py)
        self.door_learner = DoorLearner()     # doorways learned from people appearing / vanishing
        self.door_states: dict[str, DoorState] = {}   # door zone -> open / closed
        self._now = 0.0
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
        zones = [{**z, "_px": zone_to_pixels(z["polygon"], w, h)} for z in (chosen or cfg["zones"]) + self.auto_doors]
        for z in zones:
            if len(z["_px"]) < 3 or not z.get("id") or not z.get("name"):
                raise ValueError(f"zone {z.get('id')!r} needs an id, a name and at least 3 corners")
        return zones

    def set_auto_doors(self, zones: list[dict]):
        """Use the doors the AI found (they join the zones drawn in Settings)."""
        self.auto_doors = zones
        if self.size:
            self.zones = self._zones_in_pixels(self.cfg, *self.size)

    def _in_zone(self, st: "TrackState", box, z: dict, overlap: float) -> bool:
        """Area zones: the person is in the area. Door zones: the person went through the door."""
        if z.get("kind") != "door":
            return person_in_zone(box, z["_px"], overlap)
        zid = z["id"]
        pos = door_position(box, z["_px"], self.size[1] if self.size else None)
        came = st.door_from.get(zid)
        if came is None and pos in ("threshold", "beyond") and sum(st.class_votes.values()) <= 2 and not st.partial \
                and self._now >= EDGE_GRACE_SECONDS:
            came = "beyond"                          # appeared in the doorway: came from behind the door
        inside, st.door_from[zid] = door_step(pos, came, z.get("door_direction", "in"))
        if st.door_from[zid] == "front" and pos in ("threshold", "beyond"):
            st.at_door[zid] = self._now              # in the doorway: if they vanish now, they went through
        elif pos in ("front", None):
            st.at_door.pop(zid, None)
        return inside

    def _passage(self, z: dict, st: "TrackState") -> str:
        """"in" or "out" for a person who went through a door (came from the front = away from the camera)."""
        away = st.door_from.get(z["id"]) == "front"
        if z.get("auto"):
            return passage_name(away, auto_door_settings(self.cfg))
        return "in" if away else "out"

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
        self._now = elapsed_s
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
            if (new and not st.class_votes and d.cls_name == "person" and not is_partial(d.box, w, h)
                    and elapsed_s >= max(self.warmup, EDGE_GRACE_SECONDS)):
                self.door_learner.note((d.box[0] / w, d.box[1] / h, d.box[2] / w, d.box[3] / h))   # appeared here
            st.last_seen = elapsed_s
            st.last_box = d.box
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
                if not self._in_zone(st, d.box, z, overlap):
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
                # through a door, going in and coming out are two passages, never a repeat of each other
                key = f"{z['id']}|{self._passage(z, st)}" if z.get("kind") == "door" else z["id"]
                if self._duplicate(key, cat, d, elapsed_s, w, active_ids):
                    self.suppressed_duplicates += 1
                    continue
                self.recent.append(RecentAlert(key, cat, elapsed_s, (ax, ay),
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

        new_events += self._door_vanishings(ts, elapsed_s, w, h, clean, active_ids)
        self._door_states(clean, detections, elapsed_s, draw)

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

    def _door_vanishings(self, ts, elapsed_s, w, h, clean, active_ids) -> list:
        """People who reached a doorway from the front and then vanished: they went through the door
        (it closed behind them, or the camera cannot see beyond it). Also notes where people vanish,
        to learn doorways the AI does not recognise."""
        events = []
        for tid, st in list(self.tracks.items()):
            if tid in active_ids or elapsed_s - st.last_seen < DOOR_GONE_SECONDS:
                continue
            if not st.gone_noted and st.class_votes and st.class_votes.most_common(1)[0][0] == "person" and not st.partial:
                st.gone_noted = True
                b = st.last_box
                self.door_learner.note((b[0] / w, b[1] / h, b[2] / w, b[3] / h))
            for zid, at in list(st.at_door.items()):
                del st.at_door[zid]
                z = next((z for z in self.zones if z["id"] == zid), None)
                if (z is None or zid in st.reported_zones or z.get("door_direction", "in") == "out"
                        or st.last_seen - at > 3.0):
                    continue
                stable = st.class_votes.most_common(1)[0][0]
                cat = category_of(stable)
                st.reported_zones.add(zid)
                if not should_report_entry(cat, ts, z, self.records, self.cfg):
                    continue
                d = Detection(st.last_box, stable, float(np.mean(st.confidences)) if st.confidences else 0.5, tid)
                key = f"{zid}|{self._passage(z, st)}"
                if self._duplicate(key, cat, d, elapsed_s, w, active_ids):
                    self.suppressed_duplicates += 1
                    continue
                self.recent.append(RecentAlert(key, cat, elapsed_s, anchor_point(d.box), max(1.0, d.box[3] - d.box[1]), tid, d.box))
                ev = self._make_event(z, d, st, stable, cat, ts, clean, vanished=True)
                events.append(ev)
        return events

    def _door_states(self, clean, detections, elapsed_s, draw):
        """Open or closed, for every door zone; an open door is drawn in orange."""
        doors = [z for z in self.zones if z.get("kind") == "door"]
        if not doors:
            return
        gray = cv2.cvtColor(clean, cv2.COLOR_BGR2GRAY)
        people = [d.box for d in detections if category_of(d.cls_name) == "human"]
        for z in doors:
            xs, ys = z["_px"][:, 0], z["_px"][:, 1]
            ds = self.door_states.setdefault(z["id"], DoorState())
            if ds.update(gray, (xs.min(), ys.min(), xs.max(), ys.max()), people, elapsed_s) == "open":
                draw_door(draw, z["_px"], (0, 165, 255))
                cv2.putText(draw, "OPEN", (int(xs.min()) + 5, int(ys.max()) - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 165, 255), 2)

    def _make_event(self, z, d, st, stable, cat, ts, clean, vanished: bool = False) -> EntryEvent:
        t0 = time.perf_counter()
        self.n_events += 1
        ev = EntryEvent(event_id=f"EVT-{self.run_tag}-{self.n_events:03d}", zone_id=z["id"],
                        zone_name=z["name"], track_id=d.track_id, category=cat,
                        detected_class=stable, timestamp=ts.isoformat(timespec="seconds"),
                        mean_confidence=round(float(np.mean(st.confidences)), 3),
                        partially_visible=st.partial, appeared_inside=z["id"] not in st.outside_seen)
        ev.recommendation, ev.reason, ev.evidence = recommend(ev, z, self.records, self.cfg)
        assert ev.recommendation in RESPONSES
        if z.get("kind") == "door":
            ev.direction = self._passage(z, st)
            way = "Going IN through" if ev.direction == "in" else "Coming OUT through"
            ds = self.door_states.get(z["id"])
            opened = bool(ds and ds.opened_recently(self._now))
            ev.reason = f"{way} {z['name']}{' (the door was opened)' if opened else ''}. {ev.reason}"
            ev.evidence = ([f"{way.lower()} the door"] + (["the door was opened"] if opened else [])
                           + (["went through the doorway and out of sight"] if vanished else []) + ev.evidence)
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
