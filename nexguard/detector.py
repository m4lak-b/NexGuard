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
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .decision_engine import AccessRecords
from .secure_store import DEFAULT_DATA_DIR, SETTINGS_DIR, SecureStore, ensure_config, migrate_layout
from .clips import ClipRecorder
from .doors import DoorFinder, auto_door_settings, combine, door_zones
from .sources import open_reader, resolve_source

from .tracking import (EDGE_GRACE_SECONDS, CATEGORY_COLORS, RESPONSE_COLORS, Detection, TrackState,
                       RecentAlert, entry_confirmed, YoloTracker, suppress_phone_person_false_positives)
from .geometry import (zone_to_pixels, anchor_point, box_iou, area_inside, person_in_zone, DOOR_BEYOND,
                       DOOR_STEP, DOOR_FRONT, DOOR_APPROACH, DOOR_SIDE, DOOR_TALLER, DOOR_FRONT_TALLER,
                       DOOR_GONE_SECONDS, door_frame, door_position, door_step, person_in_door, draw_door,
                       is_partial, blur_region)
from .pipeline import (Pipeline)

CONFIG_DIR = SETTINGS_DIR
# the detector is in several modules; its names stay available from nexguard.detector
__all__ = ['AutoDoorScanner', 'CATEGORY_COLORS', 'CONFIG_DIR', 'DOOR_APPROACH', 'DOOR_BEYOND',
           'DOOR_FRONT', 'DOOR_FRONT_TALLER', 'DOOR_GONE_SECONDS', 'DOOR_SIDE', 'DOOR_STEP', 'DOOR_TALLER',
           'Detection', 'EDGE_GRACE_SECONDS', 'FileWatcher', 'LiveFeed', 'Pipeline', 'RESPONSE_COLORS',
           'RecentAlert', 'TrackState', 'YoloTracker', 'anchor_point', 'area_inside', 'blur_region',
           'box_iou', 'door_frame', 'door_position', 'door_step', 'draw_door', 'draw_zone',
           'entry_confirmed', 'is_partial', 'load_records', 'main', 'open_video_writer', 'person_in_door',
           'person_in_zone', 'reload_changed', 'run', 'suppress_phone_person_false_positives',
           'wants_mirror', 'zone_to_pixels']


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
    print("\nPaste this into data/settings/config.json -> zones[...].polygon (or use the dashboard's Settings page):\n")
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


class AutoDoorScanner:
    """🚪 Looks for doors in the camera's picture in the background, one second after monitoring
    starts and then every few minutes (Settings → Automatic doors), so the video never waits.
    Doors that stay in place keep their number."""

    def __init__(self, pipe: "Pipeline", settings: Callable[[], dict], finder=None, log: Callable[[str], None] = print):
        self.pipe, self.settings, self.log = pipe, settings, log
        self.finder = finder or DoorFinder()
        self.next_at, self.busy, self.failed, self.result = 1.0, False, False, None
        self.found, self.learned = None, 0

    def offer(self, frame, elapsed: float):
        cfg = self.settings()
        s = auto_door_settings(cfg)
        if not s["enabled"]:
            if self.pipe.auto_doors:
                self.pipe.set_auto_doors([])
                self.log("[doors] automatic doors switched off")
            return
        learned = self.pipe.door_learner.doors()
        if self.result is None and len(learned) != self.learned and self.found is not None:
            self.result = self.found                    # a doorway was just learned: add it now
        if self.result is not None:
            self.found, self.result, self.learned = self.result, None, len(learned)
            zones = door_zones(combine(self.found, learned), cfg, self.pipe.auto_doors)
            if [z["id"] for z in zones] != [z["id"] for z in self.pipe.auto_doors] or not self.pipe.auto_doors:
                self.log(f"[doors] {len(zones)} door(s) found automatically"
                         + (": " + ", ".join(z["name"] for z in zones) if zones else ""))
            self.pipe.set_auto_doors(zones)
        if self.busy or self.failed or elapsed < self.next_at:
            return
        self.busy, self.next_at = True, elapsed + max(1.0, float(s["rescan_minutes"])) * 60
        threading.Thread(target=self._scan, args=(frame.copy(),), daemon=True).start()

    def _scan(self, frame):
        try:
            self.result = self.finder.find(frame)
        except Exception as exc:                       # no model / no internet the first time: zones still work
            self.failed = True
            self.result = []                           # doorways learned from people still work
            self.log(f"[doors] the door finder is not available ({exc.__class__.__name__}); doors are learned from people instead")
        finally:
            self.busy = False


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
    cfg_path = ensure_config(args.config)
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
    doors = None if getattr(args, "no_auto_doors", False) else AutoDoorScanner(
        pipe, lambda: pipe.cfg, log=lambda m: print(m, flush=True))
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
            if doors:
                doors.offer(frame, elapsed)                 # before the picture is drawn on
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
    p.add_argument("--no-auto-doors", action="store_true", help="do not look for doors automatically")
    args = p.parse_args()
    migrate_layout()                           # files from the earlier layout move to their place, once
    draw_zone(args.source, args.mirror) if args.draw_zone else run(args)


if __name__ == "__main__":
    main()
