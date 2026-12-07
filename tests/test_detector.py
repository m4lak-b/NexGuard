"""Detector tests without a camera or AI model: video sources, live reconnection, and the
pipeline's crossing logic (FR2, FR3, NFR1, NFR2 behaviour) driven by synthetic detections.

Run from the project folder:  python -m pytest tests -v
"""
import time
from datetime import datetime

import numpy as np
import pytest

from nexguard.decision_engine import AccessRecords
from nexguard.detector import (
    Detection, Pipeline, anchor_point, area_inside, is_partial, person_in_zone,
    suppress_phone_person_false_positives, zone_to_pixels,
)
from nexguard.sources import LiveFrameReader, Source, resolve_source

CFG = {"detection_confidence": 0.35, "uncertain_confidence": 0.55, "confirm_frames": 3,
       "badge_window_seconds": 30,
       "zones": [{"id": "z", "name": "Zone", "polygon": [[0.5, 0.0], [1.0, 0.0], [1.0, 1.0], [0.5, 1.0]],
                  "permitted_hours": [["08:00", "18:00"]], "requires_access_record": True,
                  "animal_response": "Notify"}]}
NIGHT = datetime(2026, 11, 25, 22, 30)
W, H = 640, 480


def frame():
    return np.zeros((H, W, 3), np.uint8)


def person(x, tid, cls="person", conf=0.9, y=200):
    return Detection((x, y, x + 40, y + 120), cls, conf, tid)


def run(pipe, frames, ts=NIGHT):
    """frames: list of detection lists, one per video frame (25 fps)."""
    events = []
    for i, dets in enumerate(frames):
        ev, _ = pipe.process(frame(), ts, i / 25, dets)
        events += ev
    return events


# ---------------------------------------------------------------- sources
def test_resolve_source_kinds():
    fake_page = lambda url, h: "https://cdn.example/stream.m3u8"   # noqa: E731
    assert resolve_source("0").target == 0 and resolve_source("0").live
    assert resolve_source("rtsp://cam/stream").live
    assert resolve_source("https://x.org/live/index.m3u8").live
    assert not resolve_source("https://x.org/clip.mp4").live
    assert not resolve_source("campus_clip.mp4").live
    yt = resolve_source("https://www.youtube.com/watch?v=abc", page_resolver=fake_page)
    assert yt.live and yt.target == "https://cdn.example/stream.m3u8"
    assert yt.page_url == "https://www.youtube.com/watch?v=abc"


class FakeCap:
    def __init__(self, n_frames):
        self.n = n_frames

    def isOpened(self):
        return True

    def get(self, _):
        return 25.0

    def read(self):
        time.sleep(0.01)
        if self.n <= 0:
            return False, None
        self.n -= 1
        return True, frame()

    def release(self):
        pass


def test_live_reader_reconnects_and_re_resolves_page():
    opened, resolved = [], []

    def open_cap(target):
        opened.append(target)
        return FakeCap(5)

    def resolver(url, h):
        resolved.append(url)
        return f"https://cdn.example/new-{len(resolved)}.m3u8"

    src = Source("https://cdn.example/old.m3u8", live=True, page_url="https://www.youtube.com/watch?v=abc")
    r = LiveFrameReader(src, open_capture=open_cap, resolver=resolver, retry_seconds=0.05, log=lambda m: None)
    got = 0
    deadline = time.time() + 3
    while time.time() < deadline and r.reconnects < 2:
        ok, _ = r.read(timeout=0.5)
        got += ok
    r.release()
    assert got >= 2 and r.reconnects >= 1
    assert resolved and opened[1].startswith("https://cdn.example/new-")   # expired link refreshed


# ---------------------------------------------------------------- geometry
def test_geometry_helpers():
    assert anchor_point((10, 20, 30, 80)) == (20, 80)
    assert is_partial((0, 10, 50, 100), W, H) and not is_partial((100, 100, 200, 200), W, H)
    assert zone_to_pixels([[0.5, 0.5]], 200, 100).tolist() == [[100, 50]]


def test_phone_box_suppresses_duplicate_person_but_not_person_holding_phone():
    duplicate_person = Detection((100, 100, 140, 180), "person", 0.8, 1)
    phone = Detection((101, 101, 139, 179), "cell phone", 0.75, 2)
    assert suppress_phone_person_false_positives([duplicate_person, phone]) == []

    person_holding_phone = Detection((100, 50, 220, 350), "person", 0.9, 3)
    phone_in_hand = Detection((180, 160, 200, 200), "cell phone", 0.8, 4)
    assert suppress_phone_person_false_positives([person_holding_phone, phone_in_hand]) == [
        person_holding_phone
    ]


# ---------------------------------------------------------------- pipeline
def test_person_walking_in_at_night_escalates_once():
    pipe = Pipeline(CFG, AccessRecords([]))
    events = run(pipe, [[person(100 + 20 * i, 1)] for i in range(30)])
    assert len(events) == 1 and events[0].recommendation == "Escalate"
    assert events[0].category == "human" and not events[0].appeared_inside


def test_object_staying_outside_creates_no_event():
    pipe = Pipeline(CFG, AccessRecords([]))
    assert run(pipe, [[person(100 + i, 1)] for i in range(30)]) == []


def test_two_people_together_are_two_events_tailgating_not_merged():
    pipe = Pipeline(CFG, AccessRecords([]))
    events = run(pipe, [[person(100 + 20 * i, 1), person(130 + 20 * i, 2, y=210)] for i in range(30)])
    assert len(events) == 2


def test_duplicate_tracker_boxes_for_one_person_create_one_alert():
    pipe = Pipeline(CFG, AccessRecords([]))
    frames = []
    for i in range(30):
        primary = person(100 + 20 * i, 1)
        duplicate = Detection(primary.box, "person", primary.conf, 99)
        frames.append([primary, duplicate])
    events = run(pipe, frames)
    assert len(events) == 1
    assert pipe.suppressed_duplicates == 1


def test_tracker_id_switch_is_not_reported_twice():
    pipe = Pipeline(CFG, AccessRecords([]))
    frames = [[person(100 + 20 * i, 1)] for i in range(14)]          # enters, then lost
    frames += [[] for _ in range(5)]
    frames += [[person(380, 7)] for _ in range(10)]                    # same spot, new ID
    assert len(run(pipe, frames)) == 1


def test_same_person_in_one_zone_has_one_alert_during_five_minute_cooldown():
    cfg = {**CFG, "alert_cooldown_seconds": 300}
    pipe = Pipeline(cfg, AccessRecords([]), forget_seconds=400)
    events = []

    def process(start, frames):
        for i, dets in enumerate(frames):
            made, _ = pipe.process(frame(), NIGHT, start + i / 25, dets)
            events.extend(made)

    walking_in = [[person(100 + 20 * i, 1)] for i in range(30)]
    outside = [[person(100, 1)] for _ in range(75)]
    process(0, walking_in)          # first alert
    process(1.2, outside)            # leaves for more than reentry_seconds
    process(4.2, walking_in)         # same tracked person returns: no second alert
    process(5.4, outside)
    process(306, walking_in)         # cooldown expired: a new alert is allowed

    assert len(events) == 2
    assert pipe.suppressed_duplicates == 1


def test_vehicle_entry_does_not_create_event():
    pipe = Pipeline(CFG, AccessRecords([]), warmup_seconds=2)
    car = lambda tid: Detection((400, 300, 520, 380), "car", 0.9, tid)  # noqa: E731
    events = run(pipe, [[car(1)] for _ in range(100)])
    assert events == []


def test_unauthorized_human_during_permitted_hours_creates_event():
    pipe = Pipeline(CFG, AccessRecords([]))
    ts = datetime(2026, 11, 25, 11, 0)
    events = run(pipe, [[person(100 + 20 * i, 1)] for i in range(30)], ts)
    assert len(events) == 1 and events[0].recommendation == "Notify"


def test_person_first_seen_inside_is_reported_once_for_an_officer_to_check():
    # the model only noticed them in the zone (or they were already there): still reported, as R1
    pipe = Pipeline(CFG, AccessRecords([]))
    events = run(pipe, [[person(400, 1)] for _ in range(10)])
    assert len(events) == 1 and events[0].appeared_inside
    assert events[0].recommendation == "Request Confirmation"
    frames = [[person(250, 1)] for _ in range(3)]            # steps out for a moment and back in
    frames += [[person(400, 1)] for _ in range(10)]
    assert run(pipe, frames) == []


def test_class_flicker_uses_majority_vote():
    pipe = Pipeline(CFG, AccessRecords([]))
    frames = [[person(100 + 20 * i, 1, cls="dog" if i % 5 == 4 else "person")] for i in range(30)]
    events = run(pipe, frames)
    assert len(events) == 1 and events[0].category == "human"


def test_animal_entry_does_not_create_event():
    pipe = Pipeline(CFG, AccessRecords([]))
    events = run(pipe, [[Detection((100 + 20 * i, 300, 160 + 20 * i, 350), "dog", 0.8, 3)] for i in range(30)])
    assert events == []


def test_authorized_human_during_permitted_hours_does_not_create_event():
    records = AccessRecords([{"zone": "z", "time": "2026-11-25T17:59:59", "result": "granted"}])
    pipe = Pipeline(CFG, records)
    events = run(pipe, [[person(100 + 20 * i, 1)] for i in range(30)], datetime(2026, 11, 25, 17, 59, 58))
    assert events == []


def test_human_with_valid_badge_outside_permitted_hours_is_reported():
    records = AccessRecords([{"zone": "z", "time": "2026-11-25T22:29:59", "result": "granted"}])
    pipe = Pipeline(CFG, records)
    events = run(pipe, [[person(100 + 20 * i, 1)] for i in range(30)])
    assert len(events) == 1 and events[0].recommendation == "Notify"


def test_zone_changes_apply_without_restart():
    pipe = Pipeline(CFG, AccessRecords([]))
    run(pipe, [[] for _ in range(2)])
    moved = {**CFG, "zones": [{**CFG["zones"][0], "polygon": [[0.0, 0.0], [0.2, 0.0], [0.2, 1.0], [0.0, 1.0]]}]}
    pipe.set_config(moved)
    # walking right, away from the new zone on the left: entering the old zone no longer counts
    assert run(pipe, [[person(200 + 20 * i, 9)] for i in range(20)]) == []


# ---------------------------------------------------------------- long-running live streams
def test_tracks_that_left_are_forgotten_so_memory_stays_flat():
    pipe = Pipeline(CFG, AccessRecords([]), forget_seconds=5)
    # 500 different people pass by, one every 0.4 s (a busy street webcam): 10 frames each
    for n in range(500):
        for k in range(10):
            pipe.process(frame(), NIGHT, n * 0.4 + k * 0.04, [person(100, n + 1)])
    assert len(pipe.tracks) < 20                    # only the last few seconds are remembered


def test_person_standing_in_view_is_never_forgotten_or_reported_twice():
    pipe = Pipeline(CFG, AccessRecords([]), forget_seconds=5)
    frames = [[person(100 + 20 * i, 1)] for i in range(20)]       # walks in
    frames += [[person(500, 1)] for _ in range(25 * 30)]          # stays inside for 30 s
    events = run(pipe, frames)
    assert len(events) == 1 and 1 in pipe.tracks


# ---------------------------------------------------------------- settings reload
def test_broken_settings_keep_the_previous_zones():
    pipe = Pipeline(CFG, AccessRecords([]))
    run(pipe, [[] for _ in range(2)])
    before = [z["_px"].tolist() for z in pipe.zones]
    for broken in ({**CFG, "zones": [{"id": "z", "name": "Zone", "polygon": [[0.1, 0.1]]}]},
                   {**CFG, "zones": [{"name": "no id", "polygon": [[0, 0], [1, 0], [1, 1]]}]},
                   {"zones": CFG["zones"]}):                        # thresholds missing
        with pytest.raises((ValueError, KeyError)):
            pipe.set_config(broken)
        assert [z["_px"].tolist() for z in pipe.zones] == before and pipe.cfg is CFG
    assert len(run(pipe, [[person(100 + 20 * i, 1)] for i in range(30)])) == 1   # still detecting


def test_settings_file_is_checked_every_few_seconds_and_broken_edits_are_ignored(tmp_path):
    import json
    from nexguard.detector import FileWatcher, reload_changed
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(CFG))
    now = [0.0]
    watcher = FileWatcher([cfg_path], interval=2.0, clock=lambda: now[0])
    pipe, logs = Pipeline(CFG, AccessRecords([])), []
    run(pipe, [[] for _ in range(2)])

    moved = {**CFG, "zones": [{**CFG["zones"][0], "polygon": [[0, 0], [0.2, 0], [0.2, 1], [0, 1]]}]}
    cfg_path.write_text(json.dumps(moved))
    reload_changed(watcher, pipe, cfg_path, logs.append)
    assert logs == []                                   # not checked yet (< 2 s)
    now[0] = 2.5
    reload_changed(watcher, pipe, cfg_path, logs.append)
    assert logs == ["[config] zones reloaded"] and pipe.cfg == moved

    import os
    cfg_path.write_text('{"zones": [ half written')         # e.g. an editor saving
    os.utime(cfg_path, ns=(1, 1))                           # make sure the change is visible
    now[0] = 5.0
    reload_changed(watcher, pipe, cfg_path, logs.append)
    assert "NOT reloaded" in logs[-1] and pipe.cfg == moved   # previous settings kept


# ---------------------------------------------------------------- low frame rates and ID switches
DOORWAY = {**CFG, "confirm_seconds": 0.1,
           "zones": [{**CFG["zones"][0], "polygon": [[0.5, 0.0], [0.6, 0.0], [0.6, 1.0], [0.5, 1.0]]}]}


def run_at(pipe, frames, fps, ts=NIGHT):
    events = []
    for i, dets in enumerate(frames):
        events += pipe.process(frame(), ts, i / fps, dets)[0]
    return events


def test_walking_through_a_doorway_zone_is_caught_at_a_low_frame_rate():
    # 4 frames analysed per second (slow laptop / live stream): the person's feet are inside the
    # narrow doorway zone (x 320–384 px) for only 2 analysed frames
    xs = [180, 230, 280, 330, 360, 420, 480]                  # anchor x = x + 20
    pipe = Pipeline(DOORWAY, AccessRecords([]))
    events = run_at(pipe, [[person(x - 20, 1)] for x in xs], fps=4)
    assert len(events) == 1 and events[0].recommendation == "Escalate"


def test_one_inside_frame_is_never_enough():
    pipe = Pipeline(DOORWAY, AccessRecords([]))
    assert run_at(pipe, [[person(x - 20, 1)] for x in (200, 260, 340, 420, 480)], fps=4) == []


def test_two_quick_frames_at_full_speed_still_need_three():
    # at 25 fps two frames span only 0.04 s: noise at the zone edge must not count as an entry
    xs = [290, 300, 330, 340] + [400] * 5                     # inside for 2 frames, then outside
    pipe = Pipeline(DOORWAY, AccessRecords([]))
    assert run_at(pipe, [[person(x - 20, 1)] for x in xs], fps=25) == []


def test_new_track_id_at_the_zone_edge_is_still_reported_once():
    # the tracker loses person #1 just before the edge and calls them #2 once inside
    frames = [[person(100 + 30 * i, 1)] for i in range(7)]   # outside, walking right
    frames += [[]]                                           # lost for one frame
    frames += [[person(330 + 10 * i, 2)] for i in range(10)]  # inside under a new ID
    events = run(Pipeline(CFG, AccessRecords([])), frames)
    assert len(events) == 1 and events[0].track_id == 2


def test_new_track_far_away_does_not_inherit_a_lost_person():
    frames = [[person(100, 1)] for _ in range(5)] + [[]]
    frames += [[person(560, 2)] for _ in range(10)]           # someone else, already deep inside
    pipe = Pipeline(CFG, AccessRecords([]))
    events = run(pipe, frames)
    assert 1 in pipe.tracks                                     # not handed over: their own event
    assert [(e.track_id, e.appeared_inside) for e in events] == [(2, True)]


def test_blur_hides_everyone_in_the_snapshot(tmp_path):
    import cv2
    from nexguard.secure_store import SecureStore
    rng = np.random.default_rng(0)
    noisy = rng.integers(0, 255, (H, W, 3), dtype=np.uint8)   # sharp texture everywhere
    store = SecureStore(tmp_path)
    pipe = Pipeline(CFG, AccessRecords([]), store=store, blur_people=True)
    bystander = Detection((40, 300, 100, 460), "person", 0.9, 2)     # listed AFTER the intruder
    events = []
    for i in range(30):
        events += pipe.process(noisy.copy(), NIGHT, i / 25, [person(100 + 20 * i, 1), bystander])[0]
    assert len(events) == 1
    snap = cv2.imdecode(np.frombuffer(store.load_snapshot(events[0].snapshot), np.uint8), cv2.IMREAD_GRAYSCALE)
    sharpness = lambda img: cv2.Laplacian(img, cv2.CV_64F).var()   # noqa: E731
    x1, y1, x2, y2 = 50, 310, 90, 450                                 # inside the bystander's box
    original = cv2.cvtColor(noisy, cv2.COLOR_BGR2GRAY)[y1:y2, x1:x2]
    assert sharpness(snap[y1:y2, x1:x2]) < sharpness(original) / 20  # blurred, not just recompressed


# ---------------------------------------------------------------- saved video
@pytest.mark.parametrize("name", ["out.mp4", "out.webm"])
def test_saved_video_can_be_read_back(tmp_path, name):
    import cv2
    from nexguard.detector import open_video_writer
    logs = []
    try:
        w = open_video_writer(str(tmp_path / name), 15, (W, H), logs.append)
    except SystemExit as exc:                                  # some Linux OpenCV builds
        assert name.endswith(".webm") and "mp4" in str(exc)
        pytest.skip("this OpenCV build cannot write WebM")
    for i in range(10):
        w.write(np.full((H, W, 3), i * 20, np.uint8))
    w.release()
    cap = cv2.VideoCapture(str(tmp_path / name))
    n = 0
    while cap.read()[0]:
        n += 1
    assert n == 10
    fourcc = int(cap.get(cv2.CAP_PROP_FOURCC)).to_bytes(4, "little").decode(errors="replace").lower()
    # browsers play H.264 and VP8; the old MPEG-4 Part 2 is only allowed with a warning
    assert fourcc in ("avc1", "h264", "vp80", "vp90", "vp8\x00", "vp9\x00") or (fourcc in ("mp4v", "fmp4") and logs)


# ---------------------------------------------------------------- re-entries
def feet_at(y_bottom, tid=1, x=400):
    return Detection((x, y_bottom - 200, x + 60, y_bottom), "person", 0.9, tid)


BOTTOM = {**CFG, "zones": [{**CFG["zones"][0], "polygon": [[0.5, 0.0], [1.0, 0.0], [1.0, 0.9], [0.5, 0.9]]}]}


def test_feet_flickering_across_the_zone_edge_is_one_entry():
    # a person close to the camera, feet cut off by the image bottom: the box bottom jumps across
    # the zone's lower edge (y = 432) for 20 s; this used to create a new event at every jump
    frames = [[feet_at(470, x=100)]] * 5                       # first seen outside, left of the zone
    frames += [[feet_at(440 if (i // 4) % 2 else 425)] for i in range(25 * 20)]
    events = run(Pipeline(BOTTOM, AccessRecords([])), frames)
    assert len(events) == 1


def test_returning_within_the_alert_cooldown_does_not_repeat_the_alert():
    frames = [[person(100 + 30 * i, 1)] for i in range(12)]   # walks in (anchor x = x + 20)
    frames += [[person(100, 1)] for _ in range(25 * 3)]        # outside again for 3 s
    frames += [[person(100 + 30 * i, 1)] for i in range(12)]  # walks in again
    assert len(run(Pipeline(CFG, AccessRecords([])), frames)) == 1


# ---------------------------------------------------------------- webcam close-ups (feet out of view)
LEFT_STRIP = {**CFG, "zones": [{**CFG["zones"][0],              # like the zone drawn in the webcam test
                                "polygon": [[0.016, 0.044], [0.29, 0.044], [0.29, 0.927], [0.016, 0.927]]}]}


def close_up(x1, bottom=465, tid=1):
    return Detection((x1, 10, x1 + 150, bottom), "person", 0.7, tid)


def test_person_with_feet_out_of_view_walking_into_the_zone_is_reported_once():
    # close to the webcam: the box bottom (465) is below the zone (ends at 445), so the "feet" are
    # never inside; most of the body is, which now counts. Then they stand there for 10 s.
    frames = [[close_up(x)] for x in range(400, 10, -30)]
    frames += [[close_up(20, bottom=455 if (i // 3) % 2 else 470)] for i in range(25 * 10)]
    events = run(Pipeline(LEFT_STRIP, AccessRecords([])), frames)
    assert len(events) == 1 and events[0].recommendation == "Escalate"


def test_walking_in_from_the_image_edge_into_a_zone_at_the_edge_is_reported():
    edge_zone = {**CFG, "zones": [{**CFG["zones"][0], "polygon": [[0, 0], [0.3, 0], [0.3, 0.95], [0, 0.95]]}]}
    frames = [[] for _ in range(30)]                                   # empty for the first 1.2 s
    frames += [[Detection((0, 200, 20 + 10 * i, 420), "person", 0.9, 1)] for i in range(12)]  # first seen at the edge
    events = run(Pipeline(edge_zone, AccessRecords([])), frames)
    assert len(events) == 1


def test_person_in_front_of_a_doorway_floor_zone_is_not_an_entry():
    strip = {**CFG, "zones": [{**CFG["zones"][0], "polygon": [[0.3, 0.55], [0.7, 0.55], [0.7, 0.65], [0.3, 0.65]]}]}
    frames = [[Detection((x, 160, x + 80, 460), "person", 0.9, 1)] for x in range(50, 500, 15)]  # feet below it
    assert run(Pipeline(strip, AccessRecords([])), frames) == []


def test_person_at_the_edge_during_warm_up_is_background():
    edge_zone = {**CFG, "zones": [{**CFG["zones"][0], "polygon": [[0, 0], [0.3, 0], [0.3, 0.95], [0, 0.95]]}]}
    frames = [[Detection((0, 200, 80, 420), "person", 0.9, 1)] for _ in range(100)]   # there from the start
    assert run(Pipeline(edge_zone, AccessRecords([]), warmup_seconds=2), frames) == []


def test_person_already_in_the_zone_when_monitoring_starts_is_reported_once():
    edge_zone = {**CFG, "zones": [{**CFG["zones"][0], "polygon": [[0, 0], [0.3, 0], [0.3, 0.95], [0, 0.95]]}]}
    frames = [[Detection((0, 200, 80, 420), "person", 0.9, 1)] for _ in range(60)]    # no warm-up
    events = run(Pipeline(edge_zone, AccessRecords([])), frames)
    assert len(events) == 1 and events[0].appeared_inside


# ---------------------------------------------------------------- part of the body in the zone
# the user's webcam test (27 Nov): zone "New zone 2", a person close to the camera whose box covers
# part of the zone (about 28% of the box) while the feet point is below and right of it
USER_ZONE = {**CFG, "zones": [{**CFG["zones"][0], "polygon": [[0.0164, 0.0577], [0.2873, 0.0439],
                                                              [0.2905, 0.9216], [0.0117, 0.9271]]}]}


def test_area_inside_is_exact():
    assert area_inside((0, 0, 10, 10), [[5, -5], [20, -5], [20, 20], [5, 20]]) == 50
    assert area_inside((0, 0, 10, 10), [[20, 20], [30, 20], [30, 30]]) == 0


def test_person_covering_part_of_the_zone_with_feet_outside_counts_as_inside():
    zone_px = zone_to_pixels(USER_ZONE["zones"][0]["polygon"], W, H)
    box = (0.04 * W, 0.27 * H, 0.84 * W, 1.0 * H)
    assert person_in_zone(box, zone_px) and not person_in_zone(box, zone_px, overlap=0.5)
    assert not person_in_zone(box, zone_px, overlap=0)               # 0 = feet only
    assert not person_in_zone((0.27 * W, 0.27 * H, 0.9 * W, H), zone_px)   # just touching the edge


def test_leaning_into_the_zone_from_the_side_is_reported_once():
    beside = Detection((0.5 * W, 0.27 * H, W - 1, H - 1), "person", 0.84, 1)
    leaning = Detection((0.04 * W, 0.27 * H, 0.84 * W, H - 1), "person", 0.84, 1)
    frames = [[beside]] * 40 + [[leaning]] * 250                     # then stays there for 10 s
    events = run(Pipeline(USER_ZONE, AccessRecords([])), frames)
    assert len(events) == 1 and not events[0].appeared_inside


def test_confirm_seconds_zero_means_three_frames():
    """config.json sets confirm_seconds to 0: an alert always needs confirm_frames (3) frames."""
    from nexguard.detector import entry_confirmed
    cfg = {"confirm_frames": 3, "confirm_seconds": 0}
    assert not entry_confirmed(2, 5.0, cfg)            # 2 frames, even 5 s apart: not yet
    assert entry_confirmed(3, 0.0, cfg)
    assert entry_confirmed(2, 0.2, {**cfg, "confirm_seconds": 0.1})   # the shortcut, when turned on


def test_time_in_zone_and_second_snapshot_are_recorded(tmp_path):
    """The detector follows a reported person: second picture after 2 s, time in zone, then 'left'."""
    from nexguard.secure_store import SecureStore
    store = SecureStore(tmp_path)
    pipe = Pipeline({**CFG, "second_snapshot_seconds": 2, "stay_escalate_seconds": 60}, AccessRecords([]), store=store)
    inside = [[person(400, 1)] for _ in range(25 * 4)]        # 4 s in the zone
    outside = [[person(100, 1)] for _ in range(25 * 3)]       # then walks out
    events = run(pipe, inside + outside)
    assert len(events) == 1
    stay = store.stays()[events[0].event_id]
    assert stay["state"] == "left" and 3.7 <= stay["seconds"] <= 4.0
    assert store.load_snapshot(stay["snapshot2"]).startswith(b"\xff\xd8")
    pipe2 = Pipeline(CFG, AccessRecords([]), store=SecureStore(tmp_path / "b"))
    ev2 = run(pipe2, [[person(400, 1)] for _ in range(10)])
    pipe2.finish()                                           # monitoring stopped while inside
    assert pipe2.store.stays()[ev2[0].event_id]["state"] == "stopped"


def test_computer_camera_is_mirrored_security_cameras_are_not():
    from nexguard.detector import wants_mirror
    assert wants_mirror(resolve_source("0"))                          # built-in camera: like a mirror
    assert not wants_mirror(resolve_source("rtsp://cam/stream"))      # security camera: as filmed
    assert not wants_mirror(resolve_source("campus_clip.mp4"))        # recorded video: as filmed
    assert not wants_mirror(resolve_source("0"), "off")
    assert wants_mirror(resolve_source("rtsp://cam/stream"), "on")


def test_camera_watches_only_its_zones_and_names_its_events():
    """A camera from the Cameras page: its events carry its name; it watches only its zones."""
    left = {**CFG["zones"][0], "id": "left", "name": "Left", "polygon": [[0, 0], [0.4, 0], [0.4, 1], [0, 1]]}
    cfg = {**CFG, "zones": CFG["zones"] + [left]}
    walk = [[person(100 + 30 * i, 1)] for i in range(18)]      # walks from the left zone into the right one
    pipe = Pipeline(cfg, AccessRecords([]), camera="Gate", zone_ids=["z"])
    events = run(pipe, walk)
    assert [(e.zone_id, e.camera) for e in events] == [("z", "Gate")]
    assert [z["id"] for z in pipe.zones] == ["z"]
    gone = Pipeline(cfg, AccessRecords([]), zone_ids=["deleted"])   # its zones were deleted: watches all
    run(gone, walk[:2])
    assert [z["id"] for z in gone.zones] == ["z", "left"]


# ---------------------------------------------------------------- door zones
DOOR_CFG = {**CFG, "zones": [{**CFG["zones"][0], "id": "door", "name": "Back door", "kind": "door",
                              # door frame: top at y 0.2, threshold on the floor at y 0.8 (480 px: 96 → 384)
                              "polygon": [[0.4, 0.2], [0.6, 0.2], [0.6, 0.8], [0.4, 0.8]]}]}


def walker(cx, feet_y, height, tid=1):
    return Detection((cx - height * 0.18, feet_y - height, cx + height * 0.18, feet_y), "person", 0.9, tid)


def test_person_going_through_a_door_is_reported():
    # walks up to the door (towards it, away from the camera) and through it
    frames = [[walker(320, y, 260 - (440 - y) * 0.4)] for y in (470, 455, 440, 420, 400, 385, 370, 355, 340, 330)]
    events = run(Pipeline(DOOR_CFG, AccessRecords([])), frames)
    assert len(events) == 1 and events[0].zone_id == "door"


def test_walking_past_in_front_of_a_door_is_not_an_entry():
    # crosses the picture closer to the camera: feet below the threshold, taller than the door
    frames = [[walker(60 + 40 * i, 460, 420)] for i in range(14)]
    assert run(Pipeline(DOOR_CFG, AccessRecords([])), frames) == []
    # and further from the camera, beside the door (not between its posts)
    frames = [[walker(80 + 10 * i, 330, 200)] for i in range(10)]
    assert run(Pipeline(DOOR_CFG, AccessRecords([])), frames) == []


def test_door_geometry():
    from nexguard.detector import person_in_door
    door = zone_to_pixels(DOOR_CFG["zones"][0]["polygon"], W, H)
    assert person_in_door(walker(320, 384, 250).box, door)            # on the threshold
    assert person_in_door(walker(320, 300, 180).box, door)            # just beyond: going through
    assert not person_in_door(walker(320, 470, 300).box, door)        # in front, closer to the camera
    assert not person_in_door(walker(320, 384, 420).box, door)        # much taller than the door: in front
    assert not person_in_door(walker(200, 384, 250).box, door)        # beside the door


def test_live_feed_writes_pictures_only_while_someone_watches(tmp_path):
    from nexguard.detector import LiveFeed
    from nexguard.secure_store import SecureStore
    store = SecureStore(tmp_path)
    feed = LiveFeed(store, "cam-1", fps=5, width=320)
    assert feed.offer(frame(), now=0) is False and store.load_live("cam-1") is None   # nobody watching
    store.want_live("cam-1")
    assert feed.offer(frame(), now=1.0) is True
    assert feed.offer(frame(), now=1.1) is False                                       # at most 5 per second
    t, jpeg = store.load_live("cam-1")
    import cv2
    assert cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR).shape[1] == 320   # made smaller
    feed.close()
    assert store.load_live("cam-1") is None


def test_event_clip_has_5_seconds_before_and_10_after():
    from nexguard.clips import ClipRecorder, unpack
    saved = {}
    rec = ClipRecorder(lambda eid, data: saved.__setitem__(eid, data), fps=8, width=160)
    t = 0.0
    while t < 20:                                   # 25 fps video for 20 s, an entry at 8 s
        if abs(t - 8) < 1e-9:
            rec.start("EVT-1", t)
        rec.add(frame(), t)
        t = round(t + 0.04, 2)
    pictures, entry = unpack(saved["EVT-1"])
    times = [p[0] for p in pictures]
    assert -5.01 <= times[0] <= -4.7 and 9.6 <= times[-1] <= 10.01          # 5 s before, 10 s after
    assert times[entry] >= 0 > times[entry - 1] and 100 <= len(pictures) <= 125  # ≈8 pictures per second
    assert all(j.startswith(b"\xff\xd8") for _, j in pictures)


def test_clip_container_rejects_bad_uploads():
    import pytest as _pytest
    from nexguard.clips import ClipError, pack, unpack
    jpeg = bytes.fromhex("ffd8ffe000104a46494600010100000100010000ffd9")
    good = pack([(-1.0, jpeg), (0.0, jpeg)], 1)
    assert unpack(good) == ([(-1.0, jpeg), (0.0, jpeg)], 1)
    for bad in [b"hello", good[:-3], good.replace(b'"entry":1', b'"entry":9'), pack([(0.0, b"GIF89a")], 0)]:
        with _pytest.raises(ClipError):
            unpack(bad)


def test_door_needs_a_real_passage():
    """A door reports someone who comes up to it and goes through it, not someone walking along it
    or who comes up to it and turns away."""
    along = [[walker(100 + 35 * i, 384, 250)] for i in range(16)]                 # along the threshold, side to side
    assert run(Pipeline(DOOR_CFG, AccessRecords([])), along) == []
    up_and_away = ([[walker(320, y, 280)] for y in (470, 455, 440, 425)]          # comes up to the door…
                   + [[walker(320 + 40 * i, 440, 280)] for i in range(1, 8)])    # …and walks off along the front
    assert run(Pipeline(DOOR_CFG, AccessRecords([])), up_and_away) == []
    through = [[walker(320, y, 280 - (470 - y) * 0.5)] for y in (470, 455, 440, 425, 410, 395, 380, 365, 350, 335, 320)]
    assert len(run(Pipeline(DOOR_CFG, AccessRecords([])), through)) == 1


def test_door_direction_towards_the_camera():
    """A camera inside the room filming the door: people coming in walk towards the camera."""
    inward = {**DOOR_CFG, "zones": [{**DOOR_CFG["zones"][0], "door_direction": "out"}]}
    coming_in = [[walker(320, y, 180 + (y - 300) * 0.5)] for y in (300, 315, 330, 345, 360, 375, 390, 405, 420, 440, 460)]
    assert len(run(Pipeline(inward, AccessRecords([])), coming_in)) == 1
    going_out = [list(f) for f in reversed(coming_in)]
    assert run(Pipeline(inward, AccessRecords([])), going_out) == []
    both = {**DOOR_CFG, "zones": [{**DOOR_CFG["zones"][0], "door_direction": "both"}]}
    assert len(run(Pipeline(both, AccessRecords([])), going_out)) == 1


def test_door_step_rules():
    from nexguard.detector import door_step
    assert door_step("threshold", None) == (False, None)              # appeared in the doorway: no passage seen
    assert door_step("front", None) == (False, "front")
    assert door_step("threshold", "front") == (True, "front")
    assert door_step(None, "front") == (False, None)                  # left the door: forgotten
    assert door_step("threshold", "beyond", "in") == (False, "beyond")
    assert door_step("front", "beyond", "out") == (True, "beyond")
