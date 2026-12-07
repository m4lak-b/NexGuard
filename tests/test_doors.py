"""🚪 Automatic doors: picking doors from the AI's results, door numbers, in / out, and the
detector and server using them. The door model itself is not needed (fake results)."""
from datetime import datetime

import numpy as np

from nexguard.decision_engine import AccessRecords
from nexguard.detector import AutoDoorScanner, Detection, Pipeline
from nexguard.doors import auto_door_zone, door_zones, passage_filter, passage_name, pick_doors

W, H = 640, 480
CFG = {"detection_confidence": 0.35, "uncertain_confidence": 0.55, "confirm_frames": 3, "badge_window_seconds": 30,
       "zones": [], "auto_doors": {"permitted_hours": [], "camera_side": "outside", "report": "both"}}
NIGHT = datetime(2026, 12, 4, 22, 30)


def test_only_doors_people_walk_through_are_kept():
    found = [("door", 0.39, (0, 15, 184, 806)), ("door handle", 0.9, (300, 400, 340, 420)),
             ("car door", 0.8, (400, 300, 500, 450)), ("door", 0.05, (500, 100, 560, 400)),       # too unsure
             ("doorway", 0.3, (10, 20, 180, 800)),                                                 # same door again
             ("door", 0.2, (700, 700, 900, 760)),                                                  # lying down / tiny
             ("bathroom door", 0.11, (403, 1, 732, 848))]
    doors = pick_doors(found, 1280, 853)
    assert [d["label"] for d in doors] == ["door", "bathroom door"]                                # left to right
    assert doors[0]["polygon"][2] == [round(184 / 1280, 4), round(806 / 853, 4)]                  # bottom = threshold


def test_doors_keep_their_number_when_found_again():
    a = {"box": [0.1, 0.2, 0.3, 0.9], "polygon": [], "label": "door", "confidence": 0.3}
    b = {"box": [0.6, 0.2, 0.75, 0.9], "polygon": [], "label": "door", "confidence": 0.3}
    first = door_zones([a, b], CFG)
    assert [(z["id"], z["name"]) for z in first] == [("auto-door-1", "Door 1 (auto)"), ("auto-door-2", "Door 2 (auto)")]
    moved = {**b, "box": [0.61, 0.21, 0.76, 0.9]}
    again = door_zones([moved], CFG, first)                     # door 1 hidden by someone: kept once, door 2 stays door 2
    assert sorted(z["id"] for z in again) == ["auto-door-1", "auto-door-2"]
    gone = door_zones([moved], CFG, again)                      # missed twice: really gone
    assert [z["id"] for z in gone] == ["auto-door-2"]
    third = door_zones([a, moved, {**a, "box": [0.4, 0.2, 0.5, 0.9]}], CFG, gone)
    assert [z["id"] for z in third] == ["auto-door-1", "auto-door-2", "auto-door-3"]


def test_doorways_are_learned_from_people_appearing_and_vanishing():
    from nexguard.doors import DoorLearner, combine
    learner = DoorLearner()
    person = (0.45, 0.35, 0.52, 0.7)
    learner.note(person); learner.note((0.46, 0.36, 0.53, 0.71))
    assert learner.doors() == []                                # twice is not enough
    learner.note((0.44, 0.34, 0.51, 0.69))
    learner.note((0.0, 0.3, 0.06, 0.9))                         # walked out of the picture: not a door
    doors = learner.doors()
    assert len(doors) == 1 and doors[0]["label"] == "learned" and doors[0]["box"][3] == round(0.7, 4)   # feet = threshold
    seen = [{"box": [0.43, 0.25, 0.55, 0.72], "polygon": [], "label": "door", "confidence": 0.3}]
    assert combine(seen, doors) == seen                         # the AI saw it too: once
    assert door_zones(doors, CFG)[0]["name"] == "Door 1 (learned)"


def test_in_and_out_depend_on_where_the_camera_is():
    outside, inside = {"camera_side": "outside"}, {"camera_side": "inside"}
    assert passage_name(True, outside) == "in" and passage_name(False, outside) == "out"
    assert passage_name(True, inside) == "out" and passage_name(False, inside) == "in"
    assert passage_filter({**outside, "report": "in"}) == "in" and passage_filter({**inside, "report": "in"}) == "out"
    assert passage_filter({"report": "both"}) == "both"
    z = auto_door_zone({"auto_doors": {"work_time_rule": "badge"}}, "auto-door-3")
    assert z["name"] == "Door 3 (auto)" and z["work_time_rule"] == "badge" and auto_door_zone({}, "server-room") is None


def walker(cx, feet_y, height, tid=1):
    return Detection((cx - height * 0.18, feet_y - height, cx + height * 0.18, feet_y), "person", 0.9, tid)


def run(pipe, frames, t0=0.0):
    events = []
    for i, dets in enumerate(frames):
        events += pipe.process(np.zeros((H, W, 3), np.uint8), NIGHT, t0 + i / 25, dets)[0]
    return events


class FakeFinder:
    def __init__(self, doors):
        self.doors, self.calls = doors, 0

    def find(self, frame):
        self.calls += 1
        return self.doors


def test_detector_finds_the_door_by_itself_and_says_in_or_out():
    door = {"box": [0.4, 0.2, 0.6, 0.8], "polygon": [[0.4, 0.2], [0.6, 0.2], [0.6, 0.8], [0.4, 0.8]], "label": "door", "confidence": 0.3}
    pipe, logs = Pipeline(CFG, AccessRecords([])), []
    finder = FakeFinder([door])
    scanner = AutoDoorScanner(pipe, lambda: pipe.cfg, finder=finder, log=logs.append)
    frame = np.zeros((H, W, 3), np.uint8)
    scanner.offer(frame, 0.5)                                   # too early
    scanner.offer(frame, 1.0)                                   # scans in the background…
    import time as _t
    deadline = _t.time() + 3
    while scanner.busy and _t.time() < deadline:
        _t.sleep(0.01)
    scanner.offer(frame, 1.1)                                   # …and uses the result
    assert [z["name"] for z in pipe.auto_doors] == ["Door 1 (auto)"] and finder.calls == 1
    assert logs == ["[doors] 1 door(s) found automatically: Door 1 (auto)"]
    going_in = [[walker(320, y, 280 - (470 - y) * 0.5)] for y in (470, 455, 440, 425, 410, 395, 380, 365, 350, 335, 320)]
    ev = run(pipe, going_in)
    assert len(ev) == 1 and ev[0].zone_id == "auto-door-1" and ev[0].direction == "in"
    assert ev[0].reason.startswith("Going IN through Door 1 (auto).")
    coming_out = [[walker(320, y, 180 + (y - 300) * 0.5, tid=2)] for y in (300, 315, 330, 345, 360, 375, 390, 405, 420, 440, 460)]
    ev = run(pipe, coming_out, t0=30)                           # someone else, half a minute later
    assert len(ev) == 1 and ev[0].direction == "out" and ev[0].reason.startswith("Coming OUT through")
    walking_past = [[walker(60 + 40 * i, 460, 420, tid=3)] for i in range(14)]
    assert run(pipe, walking_past, t0=60) == []
    pipe.cfg = {**CFG, "auto_doors": {"enabled": False}}        # switched off in Settings
    scanner.offer(frame, 2.0)
    assert pipe.auto_doors == [] and pipe.zones == []


def test_door_open_or_closed_is_seen():
    """A door with a texture: it opens (the room behind shows), someone hides part of it, the light
    changes, it closes again."""
    import cv2
    from nexguard.doors import DoorState
    rng = np.random.default_rng(1)
    closed = np.full((H, W), 120, np.uint8)
    closed[100:400, 250:390] = cv2.GaussianBlur(rng.integers(0, 255, (300, 140), dtype=np.uint8), (9, 9), 0)
    opened = closed.copy()
    opened[100:400, 250:390] = cv2.GaussianBlur(rng.integers(0, 255, (300, 140), dtype=np.uint8), (9, 9), 0)   # another view
    door, s = (250, 100, 390, 400), DoorState()
    assert s.update(closed, door, [], 0.0) == "closed"
    for t in range(1, 3):
        assert s.update(closed, door, [], t) == "closed"
    s.update(opened, door, [(240, 80, 320, 420)], 3.0)                              # someone opens it, partly in front
    s.update(opened, door, [(240, 80, 320, 420)], 3.1)
    assert s.update(opened, door, [(240, 80, 320, 420)], 3.2) == "open" and s.opened_recently(10.0)
    brighter = np.clip(closed.astype(int) + 40, 0, 255).astype(np.uint8)              # lights switched on
    for t in (4.0, 4.1, 4.2):
        state = s.update(brighter, door, [], t)
    assert state == "closed"
    assert not s.opened_recently(40.0)


DOOR = {"box": [0.4, 0.2, 0.6, 0.8], "polygon": [[0.4, 0.2], [0.6, 0.2], [0.6, 0.8], [0.4, 0.8]], "label": "door", "confidence": 0.3}


def door_pipe():
    pipe = Pipeline(CFG, AccessRecords([]))
    pipe.set_auto_doors(door_zones([DOOR], CFG))
    return pipe


def test_vanishing_through_the_door_is_going_in():
    """Comes up to the door, steps into the doorway and is gone (the door closed behind them)."""
    frames = [[walker(320, y, 280 - (470 - y) * 0.5)] for y in (470, 455, 440, 425, 405)] + [[]] * 40
    ev = run(door_pipe(), frames)
    assert len(ev) == 1 and ev[0].direction == "in" and "went through the doorway and out of sight" in ev[0].evidence


def test_appearing_from_the_door_is_coming_out():
    frames = [[]] * 30 + [[walker(320, y, 180 + (y - 300) * 0.5)] for y in (330, 345, 360, 375, 390, 405, 420, 440, 460, 470)]
    ev = run(door_pipe(), frames)
    assert len(ev) == 1 and ev[0].direction == "out"


def test_close_to_the_camera_feet_out_of_the_picture():
    """Laptop camera: the person's feet are out of the picture while they walk towards the door
    behind them, then they are smaller, in the doorway, and gone."""
    close = [[Detection((250, 120, 400, H), "person", 0.9, 1)] for _ in range(6)]        # feet cut off, lined up with the door
    frames = close + [[walker(320, y, 250)] for y in (395, 385)] + [[]] * 40
    ev = run(door_pipe(), frames)
    assert len(ev) == 1 and ev[0].direction == "in"


def test_doorway_learned_from_people_without_the_ai_seeing_a_door():
    pipe, logs = Pipeline(CFG, AccessRecords([])), []
    scanner = AutoDoorScanner(pipe, lambda: pipe.cfg, finder=FakeFinder([]), log=logs.append)
    frame = np.zeros((H, W, 3), np.uint8)
    t = 2.0
    for k in range(3):                                          # three people come out of the same dark doorway
        for i in range(8):
            pipe.process(frame.copy(), NIGHT, t, [walker(500, 300 + 10 * i, 180, tid=10 + k)])
            scanner.offer(frame, t)
            t += 0.1
        t += 3
    import time as _t
    deadline = _t.time() + 3
    while scanner.busy and _t.time() < deadline:
        _t.sleep(0.01)
    scanner.offer(frame, t)
    assert [z["name"] for z in pipe.auto_doors] == ["Door 1 (learned)"]


def test_windows_blinds_and_screens_are_not_doors():
    """What the classroom tests showed: a door answer on the same spot as a surer window / blind /
    curtain answer is a window; a weak door seen in one view only is not enough; "elevator door"
    (often a whiteboard or blinds) counts for half; a door seen in two views is kept."""
    from nexguard.doors import decide_doors
    win = (0.11, 0.08, 0.30, 0.60)
    assert decide_doors([("door", 0.13, win, 2, False), ("bathroom window", 0.17, (0.07, 0.05, 0.30, 0.66), 0, False)], 742, 870) == []
    assert decide_doors([("elevator door", 0.47, (0.04, 0.13, 0.32, 0.6), 2, False)], 1280, 853) == []      # blinds
    door = (0.4, 0.4, 0.58, 1.0)
    kept = decide_doors([("bathroom door", 0.72, door, 5, False), ("mirror", 0.92, door, 0, False)], 1280, 853)
    assert [d["label"] for d in kept] == ["bathroom door"]                 # a mirror answer is no reason to drop it
    two_views = decide_doors([("door", 0.12, (0.1, 0.2, 0.25, 0.9), 0, False), ("door", 0.11, (0.1, 0.21, 0.25, 0.9), 1, False)], 1280, 853)
    assert len(two_views) == 1 and two_views[0]["views"] == 2
    assert decide_doors([("door", 0.12, (0.1, 0.2, 0.25, 0.9), 0, False)], 1280, 853) == []               # weak, once


def test_a_door_only_opens_with_someone_at_it():
    """A curtain moving or the light changing is not a door opening; someone coming through from the
    other side is (they appear within a few seconds)."""
    import cv2
    from nexguard.doors import DoorState
    rng = np.random.default_rng(3)
    closed = np.full((H, W), 120, np.uint8)
    closed[100:400, 250:390] = cv2.GaussianBlur(rng.integers(0, 255, (300, 140), dtype=np.uint8), (9, 9), 0)
    moved = closed.copy()
    moved[100:400, 250:390] = cv2.GaussianBlur(rng.integers(0, 255, (300, 140), dtype=np.uint8), (9, 9), 0)
    door = (250, 100, 390, 400)
    s = DoorState()
    s.update(closed, door, [], 0.0)
    for t in (1.0, 1.1, 1.2, 2.0, 3.0, 4.5):                    # changes, nobody near
        state = s.update(moved, door, [], t)
    assert state == "closed" and s.opened_at is None             # its new look is learned
    assert s.update(moved, door, [], 5.0) == "closed"
    s2 = DoorState()
    s2.update(closed, door, [], 0.0)
    for t in (1.0, 1.1, 1.2):                                    # opens from the other side…
        s2.update(moved, door, [], t)
    assert s2.update(moved, door, [(300, 150, 360, 400)], 2.5) == "open" and s2.opened_at == 1.2   # …someone comes through
