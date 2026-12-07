"""People and their tracks: detections, track state, the YOLO tracker, colours."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field


from .decision_engine import category_of
from .secure_store import model_path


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
    door_from: dict = field(default_factory=dict)   # door zone -> "front" / "beyond": where they came from
    at_door: dict = field(default_factory=dict)     # door zone -> elapsed s: reached the doorway from the front
    gone_noted: bool = False                        # its vanishing was noted (door learning)
    last_box: tuple = (0.0, 0.0, 0.0, 0.0)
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



# ---------------------------------------------------------------- YOLO wrapper
class YoloTracker:
    """YOLO11 + ByteTrack. `imgsz` above 640 helps with small, distant people on wide webcams."""

    def __init__(self, model_name: str, conf: float, imgsz: int = 640):
        from ultralytics import YOLO          # imported here so tests don't need it
        self.model = YOLO(model_path(model_name))       # models/, downloaded there the first time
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
