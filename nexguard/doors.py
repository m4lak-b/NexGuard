"""🚪 Automatic doors: the AI finds the doors in a camera's picture by itself, so nobody has to draw
them. Each door found becomes a door zone ("Door 1 (auto)"), and people going through it are
reported as GOING IN or COMING OUT.

The people detector (YOLO11) only knows 80 kinds of objects and no doors, so doors are found by
YOLOE in its prompt-free form, which recognises several thousand kinds of objects, doors among
them. It runs when a camera starts and again every few minutes (not on every picture), about 0.1 s
each time. The model (yoloe-11s-seg-pf.pt, 28 MB) is downloaded the first time.

Which way is "in"? A door has two sides; the camera films it from one of them. With the camera
outside (in the corridor, filming the door), people walking away from the camera through the door
are going in. With the camera inside the room, it is the other way round (`camera_side`).
"""
from __future__ import annotations

import threading

from .secure_store import model_path

DOOR_MODEL = "yoloe-11s-seg-pf.pt"              # in models/, downloaded there the first time (not in git)
# names of the model's vocabulary that are doors people walk through (not "car door", "door handle"…)
DOOR_NAMES = {"door", "doorway", "front door", "bathroom door", "elevator door", "garage door", "barn door",
              "sliding door", "screen door", "revolving door", "glass door", "french door", "entrance", "gate"}
MIN_CONFIDENCE = 0.08          # this model is cautious with doors: 0.1–0.4 is usual for a real door
MIN_HEIGHT = 0.15              # a door is at least this share of the picture's height…
MAX_WIDTH = 0.8                # …and narrower than most of the picture

# Doors are looked for again every minute (a full search takes about half a second): the door list
# follows the camera live, and a door must be found again to stay (see door_zones).
DEFAULT_AUTO_DOORS = {"enabled": True, "camera_side": "outside", "report": "both",
                      "permitted_hours": [["08:00", "18:00"]], "requires_access_record": True,
                      "work_time_rule": "allowed", "rescan_minutes": 1}
# Things the AI also sees that are NOT doors people walk through. A door answer on the same spot
# as one of these, at least as sure, is rejected (a window with a curtain, blinds, a projector screen…).
NOT_A_DOOR_WORDS = ("window", "blind", "curtain", "shutter", "screen", "whiteboard", "blackboard")
# Some door names are used by the AI for other things: in classrooms "elevator door" is usually a
# whiteboard, a screen or blinds, so it counts for less.
NAME_WEIGHT = {"elevator door": 0.5, "screen door": 0.8}
SURE_ALONE = 0.3        # a door seen in one view only must be at least this sure (weighted)


def auto_door_settings(cfg: dict) -> dict:
    return {**DEFAULT_AUTO_DOORS, **{k: v for k, v in (cfg.get("auto_doors") or {}).items() if k in DEFAULT_AUTO_DOORS}}


def passage_filter(settings: dict) -> str:
    """The door rule's direction ("in" = away from the camera, "out" = towards it, "both") for the
    passages to report ("in", "out" or "both", as people see it)."""
    report = settings.get("report", "both")
    if report == "both":
        return "both"
    away_is_in = settings.get("camera_side", "outside") == "outside"
    return "in" if (report == "in") == away_is_in else "out"


def passage_name(away: bool, settings: dict) -> str:
    """"in" or "out" (as people see it) for a passage away from / towards the camera."""
    return "in" if away == (settings.get("camera_side", "outside") == "outside") else "out"


def _iou(a, b) -> float:
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _inside(a, b) -> float:
    """Share of box a that lies inside box b."""
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    area = (a[2] - a[0]) * (a[3] - a[1])
    return max(0.0, x2 - x1) * max(0.0, y2 - y1) / area if area > 0 else 0.0


def pick_doors(found: list[tuple[str, float, tuple]], w: int, h: int) -> list[dict]:
    """From the model's results [(name, confidence, (x1, y1, x2, y2) in pixels)], the doors people can
    walk through, left to right: {box (0–1), polygon (4 corners, 0–1), confidence, label}."""
    keep = []
    for name, conf, (x1, y1, x2, y2) in sorted(found, key=lambda f: -f[1]):
        if name not in DOOR_NAMES or conf < MIN_CONFIDENCE:
            continue
        bw, bh = (x2 - x1) / w, (y2 - y1) / h
        if (bh < MIN_HEIGHT or bw > MAX_WIDTH or (bh < bw * 0.9 and name != "garage door")
                or (y2 - y1) > 7 * max(1.0, x2 - x1)):           # a thin strip (a door's edge or frame), not a door
            continue                                       # too small, too wide, or lying down: not a door to walk through
        box = (x1 / w, y1 / h, x2 / w, y2 / h)
        if any(_iou(box, k["box"]) > 0.3 or _inside(box, k["box"]) > 0.6 or _inside(k["box"], box) > 0.8 for k in keep):
            continue                                       # the same door found twice, part of a door, or a door inside a doorway
        keep.append({"box": box, "confidence": round(conf, 3), "label": name})
    keep.sort(key=lambda d: d["box"][0])
    for d in keep:
        x1, y1, x2, y2 = (round(min(1.0, max(0.0, v)), 4) for v in d["box"])
        d["box"] = [x1, y1, x2, y2]
        d["polygon"] = [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]   # the bottom side is the threshold
    return keep


def door_zones(doors: list[dict], cfg: dict, previous: list[dict] | None = None) -> list[dict]:
    """Door zones for the doors found, with the rules of Settings → Automatic doors. A door that
    was already there keeps its number, so events and the time in zone stay with the same door."""
    s = auto_door_settings(cfg)
    previous = previous or []
    ids: list[str | None] = []
    for d in doors:                                       # 1. doors seen before keep their number
        match = next((p["id"] for p in previous if p["id"] not in ids and _iou(d["box"], p["_box"]) > 0.3), None)
        ids.append(match)
    # 2. a door not found this time (someone standing in front of it…) stays until it is missed twice
    kept = [p for p in previous if p["id"] not in ids and p.get("_missed", 0) < 1]
    doors = list(doors) + [{"box": p["_box"], "polygon": p["polygon"], "label": p.get("_label", "door"), "confidence": 0.0,
                            "_missed": p.get("_missed", 0) + 1} for p in kept]
    ids += [p["id"] for p in kept]
    zones, n = [], 1
    for d, zid in zip(doors, ids):                        # 3. new doors get the first free number
        if zid is None:
            while f"auto-door-{n}" in ids:
                n += 1
            zid = f"auto-door-{n}"
            ids[ids.index(None)] = zid
        n_door = zid.rsplit("-", 1)[1]
        learned = d.get("label") == "learned"
        zones.append({"id": zid, "name": f"Door {n_door} ({'learned' if learned else 'auto'})", "kind": "door", "auto": True,
                      "_box": d["box"], "_label": d.get("label", "door"), "_missed": d.get("_missed", 0),
                      "polygon": d["polygon"], "door_direction": passage_filter(s),
                      "permitted_hours": s["permitted_hours"], "requires_access_record": s["requires_access_record"],
                      "work_time_rule": s["work_time_rule"], "animal_response": "Notify"})
    return zones


def auto_door_zone(cfg: dict, zone_id: str, name: str = "") -> dict | None:
    """The rules for an automatic door found by a browser camera (the server only knows its id)."""
    if not zone_id.startswith("auto-door-"):
        return None
    s = auto_door_settings(cfg)
    return {"id": zone_id, "name": name or f"Door {zone_id.rsplit('-', 1)[1]} (auto)", "kind": "door", "auto": True,
            "polygon": [], "permitted_hours": s["permitted_hours"], "requires_access_record": s["requires_access_record"],
            "work_time_rule": s["work_time_rule"], "animal_response": "Notify"}


def not_a_door(name: str) -> bool:
    return name not in DOOR_NAMES and name != "window frame" and any(w in name for w in NOT_A_DOOR_WORDS)


def decide_doors(dets: list, w: int, h: int) -> list[dict]:
    """The doors among everything the AI saw in the views of one picture.
    dets: [(name, confidence, (x1, y1, x2, y2) in 0–1, view number, cut by a quarter's edge)].
    A door must be seen in two views (whole picture, mirror, quarters) or once with good confidence,
    and is rejected when a window, blind, curtain or screen answer at least as sure covers the same spot."""
    cands = []
    for name, conf, b, view, cut in dets:
        if name not in DOOR_NAMES or conf < MIN_CONFIDENCE:
            continue
        bw, bh = b[2] - b[0], b[3] - b[1]
        if (bh < MIN_HEIGHT or bw > MAX_WIDTH or (bh < bw * 0.9 and name != "garage door")
                or bh * h > 7 * max(1.0, bw * w)):           # too small, too wide, lying down, or a thin strip
            continue
        cands.append((name, conf, b, view, cut))
    groups: list[list] = []
    for cand in sorted(cands, key=lambda x: -x[1]):         # the same door seen in several views
        for g in groups:
            if any(_iou(cand[2], o[2]) > 0.3 or _inside(cand[2], o[2]) > 0.6 or _inside(o[2], cand[2]) > 0.8 for o in g):
                g.append(cand)
                break
        else:
            groups.append([cand])
    doors = []
    for g in groups:
        views = {x[3] for x in g}
        surest = max(x[1] for x in g)
        weighted = max(x[1] * NAME_WEIGHT.get(x[0], 1.0) for x in g)
        best = max(g, key=lambda x: (not x[4], x[1]))        # a whole view (not cut by a quarter) first
        if len(views) < 2 and weighted < SURE_ALONE:
            continue
        if any(not_a_door(n) and c >= surest and (_iou(best[2], b) >= 0.4 or _inside(b, best[2]) >= 0.7)
               for n, c, b, _, _ in dets):
            continue                                          # rather a window, blinds, a curtain, a screen
        x1, y1, x2, y2 = (round(min(1.0, max(0.0, v)), 4) for v in best[2])
        doors.append({"box": [x1, y1, x2, y2], "polygon": [[x1, y1], [x2, y1], [x2, y2], [x1, y2]],
                      "confidence": round(surest, 3), "label": best[0], "views": len(views)})
    # a door inside a doorway, or two pieces of one door: keep one
    doors.sort(key=lambda d: -d["confidence"])
    kept = []
    for d in doors:
        if not any(_iou(d["box"], k["box"]) > 0.3 or _inside(d["box"], k["box"]) > 0.6 or _inside(k["box"], d["box"]) > 0.8 for k in kept):
            kept.append(d)
    return sorted(kept, key=lambda d: d["box"][0])


class DoorFinder:
    """Loads the door model on first use (a few seconds) and finds the doors in a BGR picture."""

    def __init__(self, model: str = DOOR_MODEL):
        self.model_name, self.model, self.lock = model, None, threading.Lock()

    def _load(self):
        if self.model is None:
            from ultralytics import YOLOE            # imported here so tests and the server start fast
            self.model = YOLOE(model_path(self.model_name))
        return self.model

    def find(self, frame) -> list[dict]:
        """Looks at the whole picture, its mirror image, and four overlapping enlarged quarters (small
        and distant doors), keeping everything the AI recognises, then decides (decide_doors)."""
        import cv2
        h, w = frame.shape[:2]
        views = [(frame, 0, 0, False), (cv2.flip(frame, 1), 0, 0, True)]
        if min(w, h) >= 360:
            tw, th = int(w * 0.6), int(h * 0.6)
            views += [(frame[y:y + th, x:x + tw], x, y, False) for y in (0, h - th) for x in (0, w - tw)]
        m, dets = 4, []
        with self.lock:
            model = self._load()
            for k, (img, ox, oy, flipped) in enumerate(views):
                r = model.predict(img, conf=0.04, verbose=False)[0]
                if r.boxes is None:
                    continue
                vh, vw = img.shape[:2]
                for b, c, p in zip(r.boxes.xyxy.tolist(), r.boxes.cls.tolist(), r.boxes.conf.tolist()):
                    x1, y1, x2, y2 = b
                    cut = (x1 <= m and ox > 0) or (y1 <= m and oy > 0) or (x2 >= vw - m and ox + vw < w) \
                        or (y2 >= vh - m and oy + vh < h)
                    if flipped:
                        x1, x2 = w - x2, w - x1
                    dets.append((r.names[int(c)], float(p), ((x1 + ox) / w, (y1 + oy) / h, (x2 + ox) / w, (y2 + oy) / h), k, cut))
        return decide_doors(dets, w, h)


class DoorLearner:
    """Doorways learned from people: places where people keep appearing from or vanishing into,
    away from the picture's edges (someone walking out of the picture is not using a door). After
    `needed` such moments at the same place, it is a door, even if the AI does not recognise it
    (a dark door, an open doorway, a door half hidden)."""

    def __init__(self, needed: int = 3, edge: float = 0.03):
        self.needed, self.edge, self.spots = needed, edge, []

    def note(self, box) -> None:
        """box: the person (0–1) when they appeared or vanished."""
        x1, y1, x2, y2 = box
        if x1 < self.edge or x2 > 1 - self.edge or y2 > 1 - self.edge or y2 - y1 < 0.08:
            return
        for s in self.spots:
            if _iou(box, s["box"]) > 0.25:
                k = s["count"]
                s["box"] = [(v * k + n) / (k + 1) for v, n in zip(s["box"], box)]
                s["count"] = k + 1
                return
        self.spots.append({"box": list(box), "count": 1})

    def doors(self) -> list[dict]:
        out = []
        for s in self.spots:
            if s["count"] < self.needed:
                continue
            x1, y1, x2, y2 = s["box"]
            cx, half, top = (x1 + x2) / 2, max(x2 - x1, (y2 - y1) * 0.45) * 0.7, y1 - (y2 - y1) * 0.12
            box = [round(max(0.0, cx - half), 4), round(max(0.0, top), 4), round(min(1.0, cx + half), 4), round(min(1.0, y2), 4)]
            out.append({"box": box, "polygon": [[box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]]],
                        "label": "learned", "confidence": 0.0})
        return out


def combine(found: list[dict], learned: list[dict]) -> list[dict]:
    """The doors the AI saw, plus the learned doorways it did not see."""
    return sorted(found + [d for d in learned if not any(_iou(d["box"], f["box"]) > 0.2 or _inside(d["box"], f["box"]) > 0.5
                                                         for f in found)], key=lambda d: d["box"][0])


class DoorState:
    """Is the door open? The door's picture is compared with how it looks closed (learnt when
    nobody is in front of it). A big change that lasts (the door swings open, the room behind it
    shows) means open; looking like the closed door again means closed. The comparison ignores the
    parts hidden by people and changes of light (normalised correlation)."""

    SIZE = (16, 32)            # the door, made small: width × height

    PERSON_WINDOW = 3.0        # a door only opens with someone at it within this many seconds

    def __init__(self, open_below: float = 0.45, closed_above: float = 0.75, frames: int = 3):
        self.open_below, self.closed_above, self.frames = open_below, closed_above, frames
        self.ref = None
        self.state = "unknown"
        self.streak = 0
        self.opened_at: float | None = None
        self.score: float | None = None
        self.person_at: float = -1e9          # last time someone was at the door
        self.changed_at: float | None = None  # the door looks open, nobody seen at it yet

    def update(self, gray, box, people: list, now: float) -> str:
        """gray: the picture in grey levels; box: the door (pixels); people: their boxes (pixels)."""
        import cv2
        import numpy as np
        h, w = gray.shape[:2]
        bx1, by1, bx2, by2 = box
        mx, my = (bx2 - bx1) * 0.3, (by2 - by1) * 0.1
        if any(px1 < bx2 + mx and px2 > bx1 - mx and py1 < by2 + my and py2 > by1 - my for px1, py1, px2, py2 in people):
            self.person_at = now                     # someone at (or right next to) the door
        x1, y1, x2, y2 = (int(round(v)) for v in box)
        x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
        if x2 - x1 < 6 or y2 - y1 < 12:
            return self.state
        crop = cv2.resize(gray[y1:y2, x1:x2], self.SIZE, interpolation=cv2.INTER_AREA).astype(np.float32)
        hidden = np.zeros((y2 - y1, x2 - x1), np.uint8)
        for px1, py1, px2, py2 in people:
            hidden[max(0, int(py1) - y1):max(0, int(py2) - y1), max(0, int(px1) - x1):max(0, int(px2) - x1)] = 1
        visible = cv2.resize(hidden, self.SIZE, interpolation=cv2.INTER_NEAREST) == 0
        share = float(visible.mean())
        if self.ref is None:
            if share > 0.95:                        # nobody in front: this is the closed door
                self.ref, self.state = crop, "closed"
            return self.state
        if share < 0.35:                            # mostly hidden by someone: cannot tell
            return self.state
        a, b = crop[visible], self.ref[visible]
        a0, b0 = a - a.mean(), b - b.mean()
        spread = float(np.sqrt((a0 ** 2).mean() * (b0 ** 2).mean()))
        if spread < 9.0:                            # a plain door with no texture: compare brightness instead
            diff = float(np.abs(a - b).mean())
            score = 1.0 - min(1.0, diff / 50.0)
        else:
            score = float((a0 * b0).mean() / spread)
        self.score = score
        wants = "open" if score < self.open_below else "closed" if score > self.closed_above else self.state
        if wants != self.state and self.state != "unknown":
            self.streak += 1
            if self.streak >= self.frames:
                if wants == "open" and now - self.person_at > self.PERSON_WINDOW:
                    # it changed but nobody is at the door (a curtain moving, the light, the camera):
                    # wait a moment for someone coming through from the other side, else it is the
                    # new look of the closed door
                    self.changed_at = self.changed_at if self.changed_at is not None else now
                    if now - self.changed_at > self.PERSON_WINDOW:
                        self.ref, self.streak, self.changed_at = crop, 0, None
                    return self.state
                self.state, self.streak = wants, 0
                if wants == "open":
                    self.opened_at = self.changed_at if self.changed_at is not None else now
                self.changed_at = None
        else:
            self.streak = 0
            self.changed_at = None
        if self.state == "closed" and share > 0.95 and score > 0.85:   # follow slow changes of light
            self.ref = self.ref * 0.95 + crop * 0.05
        return self.state

    def opened_recently(self, now: float, within: float = 20.0) -> bool:
        return self.opened_at is not None and now - self.opened_at <= within
