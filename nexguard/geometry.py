"""Where a person is: zones (areas) and doors in the picture, boxes, blurring."""
from __future__ import annotations


import cv2
import numpy as np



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
# Where the feet are, as a share of the door's height (in the picture) from the threshold:
DOOR_BEYOND = 0.6    # up to this far beyond the threshold (seen through the door): "beyond"
DOOR_STEP = 0.15     # this close behind / DOOR_FRONT in front of it: "threshold" (boxes are not exact)
DOOR_FRONT = 0.1
DOOR_APPROACH = 0.8  # up to this far in front of it: "front", coming up to the door (or walking past)
DOOR_SIDE = 0.35     # "front" also reaches this share of the door's width beside each post
DOOR_TALLER = 1.3    # in the doorway a person is at most this much taller than the door
DOOR_FRONT_TALLER = 2.0
DOOR_GONE_SECONDS = 1.0     # out of sight this long after reaching a doorway from the front: went through


def door_frame(px):
    """(top-left, top-right, bottom-left, bottom-right) of a door drawn with 4 corners."""
    pts = sorted(((float(x), float(y)) for x, y in px), key=lambda p: p[1])
    (tl, tr), (bl, br) = sorted(pts[:2]), sorted(pts[2:])
    return tl, tr, bl, br


def _x_at(a, b, y):
    return a[0] if b[1] == a[1] else a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1])


def door_position(box, px, frame_h: int | None = None) -> str | None:
    """Where a person is with respect to a door: "front" (coming up to it, or walking past in front
    of it), "threshold" (in the doorway), "beyond" (through it, seen through the opening) or None
    (elsewhere: beside the door, far away, or much taller than the door, i.e. close to the camera)."""
    if len(px) != 4:
        return None
    tl, tr, bl, br = door_frame(px)
    door_h = ((bl[1] - tl[1]) + (br[1] - tr[1])) / 2
    if door_h <= 0:
        return None
    x1, y1, x2, y2 = box
    ax, ay = anchor_point(box)
    k = min(1.0, max(0.0, (ax - bl[0]) / (br[0] - bl[0]))) if br[0] != bl[0] else 0.5
    ty = bl[1] + (br[1] - bl[1]) * k
    left, right = _x_at(tl, bl, ay), _x_at(tr, br, ay)
    height = y2 - y1
    if frame_h and y2 >= frame_h - 4 and ay > ty + DOOR_FRONT * door_h:
        # close to the camera, feet out of the picture: in front of the door if the person is lined
        # up with it (they are between the camera and the door)
        lo, hi = min(tl[0], bl[0]), max(tr[0], br[0])
        side = DOOR_SIDE * max(1.0, hi - lo)
        return "front" if lo - side <= (x1 + x2) / 2 <= hi + side and height >= 0.6 * door_h else None
    if ty + DOOR_FRONT * door_h < ay <= ty + DOOR_APPROACH * door_h:
        side = DOOR_SIDE * max(1.0, right - left)
        ok = left - side <= ax <= right + side and height <= DOOR_FRONT_TALLER * door_h
        return "front" if ok else None
    if not ty - DOOR_BEYOND * door_h <= ay <= ty + DOOR_FRONT * door_h:
        return None
    if not left <= ax <= right or height > DOOR_TALLER * door_h:
        return None
    if max(0.0, min(x2, right) - max(x1, left)) < 0.5 * (x2 - x1):
        return None
    return "beyond" if ay < ty - DOOR_STEP * door_h else "threshold"


def door_step(pos: str | None, came_from: str | None, direction: str = "in") -> tuple[bool, str | None]:
    """Did the person go through the door? Returns (inside, where they came from).

    "in" (default): they came up to the door from the front, then stepped into the doorway or went
    through (away from the camera). "out": they came through the doorway towards the camera.
    "both": either. Walking past in front of the door, or along it, is never a passage: the person
    must come from one side and reach the doorway."""
    if pos is None:
        return False, None
    inside = ((direction in ("in", "both") and came_from == "front" and pos in ("threshold", "beyond"))
              or (direction in ("out", "both") and came_from == "beyond" and pos in ("threshold", "front")))
    if not inside and pos in ("front", "beyond"):
        came_from = pos
    return inside, came_from


def person_in_door(box, px) -> bool:
    """In the doorway or just beyond it (geometry only; the passage itself is `door_step`)."""
    return door_position(box, px) in ("threshold", "beyond")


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
