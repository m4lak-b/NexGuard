"""Short video clips of events: about 5 s before and 10 s after the entry.

A clip is a sequence of JPEG pictures with their times, so the browser camera and the Python
detector make the same kind of clip and the dashboard plays it without any video codec:

    b"NXCLIP1\\n" + JSON header + b"\\n" + JPEG 1 + JPEG 2 + …
    header: {"entry": index of the first picture at or after the entry,
             "t": [seconds relative to the entry, one per picture], "sizes": [bytes, one per picture]}

Clips are stored encrypted next to the snapshots and deleted with their event. `to_video` makes
an MP4 (H.264) or WebM from a clip for download.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

MAGIC = b"NXCLIP1\n"
MAX_BYTES = 12 * 1024 * 1024          # a 15 s clip at ~8 pictures/s, 640 px wide, is 2–4 MB
MAX_PICTURES = 400
BEFORE_SECONDS, AFTER_SECONDS = 5.0, 10.0


class ClipError(ValueError):
    pass


def pack(pictures: list[tuple[float, bytes]], entry: int) -> bytes:
    """pictures: [(seconds relative to the entry, JPEG)], oldest first."""
    header = {"entry": int(entry), "t": [round(float(t), 3) for t, _ in pictures], "sizes": [len(j) for _, j in pictures]}
    return MAGIC + json.dumps(header, separators=(",", ":")).encode() + b"\n" + b"".join(j for _, j in pictures)


def unpack(data: bytes) -> tuple[list[tuple[float, bytes]], int]:
    """Checks a clip (e.g. uploaded by a browser) and returns (pictures, entry index)."""
    if len(data) > MAX_BYTES:
        raise ClipError("the clip is too large")
    if not data.startswith(MAGIC):
        raise ClipError("not a NexGuard clip")
    end = data.find(b"\n", len(MAGIC))
    if end < 0 or end - len(MAGIC) > 64 * 1024:
        raise ClipError("the clip has no header")
    try:
        header = json.loads(data[len(MAGIC):end])
        times, sizes, entry = header["t"], header["sizes"], int(header["entry"])
    except (ValueError, KeyError, TypeError):
        raise ClipError("the clip header is damaged") from None
    if not (isinstance(times, list) and isinstance(sizes, list) and len(times) == len(sizes)
            and 1 <= len(sizes) <= MAX_PICTURES and 0 <= entry <= len(sizes)):
        raise ClipError("the clip header is damaged")
    if any(not isinstance(n, int) or n <= 0 for n in sizes) or any(not isinstance(t, (int, float)) for t in times):
        raise ClipError("the clip header is damaged")
    body, pos, out = data[end + 1:], 0, []
    if sum(sizes) != len(body):
        raise ClipError("the clip is incomplete")
    for t, n in zip(times, sizes):
        jpeg = body[pos:pos + n]
        if not jpeg.startswith(b"\xff\xd8"):
            raise ClipError("a picture of the clip is not a JPEG")
        out.append((float(t), jpeg))
        pos += n
    return out, entry


class ClipRecorder:
    """Keeps the last `before` seconds of pictures; when an event starts, records `after` more
    seconds and hands the finished clip to `save(event_id, clip_bytes)`. `now` is the video time
    in seconds (live time for cameras), so recorded files make clips at the right speed."""

    def __init__(self, save, before: float = BEFORE_SECONDS, after: float = AFTER_SECONDS, fps: float = 8.0,
                 width: int = 640, quality: int = 65):
        self.save, self.before, self.after = save, before, after
        self.every, self.width, self.quality = 1.0 / fps, width, quality
        self.ring: list[tuple[float, bytes]] = []
        self.active: dict[str, dict] = {}
        self._last = -1e9

    def _encode(self, frame) -> bytes | None:
        import cv2
        h, w = frame.shape[:2]
        if w > self.width:
            frame = cv2.resize(frame, (self.width, round(h * self.width / w)), interpolation=cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        return jpg.tobytes() if ok else None

    def start(self, event_id: str, now: float):
        if event_id not in self.active:
            self.active[event_id] = {"at": now, "pictures": [p for p in self.ring if now - p[0] <= self.before]}

    def add(self, frame, now: float):
        if now - self._last >= self.every - 1e-6:
            # keep 8 pictures per second on average whatever the video's own rate
            self._last = now if now - self._last > 2 * self.every else self._last + self.every
            jpeg = self._encode(frame)
            if jpeg:
                self.ring = [p for p in self.ring if now - p[0] <= self.before] + [(now, jpeg)]
                for rec in self.active.values():
                    rec["pictures"].append((now, jpeg))
        for event_id in [e for e, rec in self.active.items() if now - rec["at"] >= self.after]:
            self._finish(event_id)

    def _finish(self, event_id: str):
        rec = self.active.pop(event_id)
        pictures = [(t - rec["at"], j) for t, j in rec["pictures"]][-MAX_PICTURES:]
        if not pictures:
            return
        entry = next((i for i, (t, _) in enumerate(pictures) if t >= -1e-6), len(pictures))
        try:
            self.save(event_id, pack(pictures, entry))
        except (OSError, ValueError) as exc:
            print(f"[clip] {event_id} not saved: {exc}", flush=True)

    def finish_all(self):
        """Monitoring stops: save what was recorded so far."""
        for event_id in list(self.active):
            self._finish(event_id)


def to_video(data: bytes, webm: bool = False) -> bytes:
    """An MP4 (H.264) or WebM file of the clip, for download."""
    import cv2
    import numpy as np
    from .detector import open_video_writer
    pictures, _ = unpack(data)
    frames = [cv2.imdecode(np.frombuffer(j, np.uint8), cv2.IMREAD_COLOR) for _, j in pictures]
    frames = [f for f in frames if f is not None]
    if not frames:
        raise ClipError("the clip has no pictures")
    span = pictures[-1][0] - pictures[0][0]
    fps = max(1.0, min(30.0, (len(frames) - 1) / span)) if span > 0 else 8.0
    h, w = frames[0].shape[:2]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / ("clip.webm" if webm else "clip.mp4")
        writer = open_video_writer(str(path), fps, (w, h), log=lambda m: None)
        for f in frames:
            writer.write(f if f.shape[:2] == (h, w) else cv2.resize(f, (w, h)))
        writer.release()
        return path.read_bytes()
