"""Video sources for the detector: files, webcams, IP cameras and public live webcams.

    resolve_source("campus.mp4")                         -> recorded file (every frame is processed)
    resolve_source("0")                                  -> webcam
    resolve_source("rtsp://user:pass@ip/stream")         -> IP camera
    resolve_source("https://example.com/live.m3u8")      -> HLS live stream
    resolve_source("https://www.youtube.com/watch?v=…")  -> public live webcam page (resolved with yt-dlp)

For live sources, `LiveFrameReader` reads in a background thread and keeps only the newest
frame, so detection never falls behind real time (NFR1), and it reconnects automatically
when the stream drops (re-resolving the page URL, because stream links expire).

Only use cameras whose owners publish them for public viewing, and check the site's terms.
Never use sites that list hacked or unsecured private cameras.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Callable

import cv2

VIDEO_FILE = re.compile(r"\.(mp4|avi|mov|mkv|webm|m4v|mpg|mpeg|wmv)(\?|$)", re.I)
DIRECT_STREAM = re.compile(r"\.(m3u8|mjpg|mjpeg|mpd)(\?|$)", re.I)


@dataclass
class Source:
    target: str | int          # what cv2.VideoCapture opens
    live: bool                 # True = real-time stream (use the wall clock, drop stale frames)
    page_url: str | None = None  # original web page, re-resolved on reconnect


def resolve_page(url: str, max_height: int = 1080) -> str:
    """Turn a web page with a live video (YouTube, many webcam sites) into a direct stream URL."""
    try:
        import yt_dlp
    except ImportError as exc:                     # pragma: no cover - depends on install
        raise SystemExit("Live web pages need yt-dlp:  pip install yt-dlp") from exc
    opts = {"quiet": True, "no_warnings": True, "skip_download": True,
            "format": f"best[height<={max_height}][vcodec!=none]/best"}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if "entries" in info:                          # channel /live page or playlist
        info = next(e for e in info["entries"] if e)
    stream = info.get("url") or (info.get("requested_formats") or [{}])[0].get("url")
    if not stream:
        raise SystemExit(f"No playable video stream found on {url}")
    return stream


def local_network_camera(url: str) -> bool:
    """An address on this network (an IP such as 192.168.1.20, localhost or name.local): a camera or
    a phone camera app streaming directly, never a web page to look into."""
    import ipaddress
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "").lower()
    if host == "localhost" or host.endswith(".local"):
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def resolve_source(src: str, max_height: int = 1080,
                   page_resolver: Callable[[str, int], str] = resolve_page) -> Source:
    s = str(src).strip()
    if s.isdigit():
        return Source(int(s), live=True)
    if s.startswith(("rtsp://", "rtmp://", "udp://", "srt://")):
        return Source(s, live=True)
    if s.startswith(("http://", "https://")):
        if DIRECT_STREAM.search(s) or (local_network_camera(s) and not VIDEO_FILE.search(s)):
            return Source(s, live=True)
        if VIDEO_FILE.search(s):
            return Source(s, live=False)
        return Source(page_resolver(s, max_height), live=True, page_url=s)
    return Source(s, live=False)                   # local file


class LiveFrameReader:
    """Reads a live stream in the background and always returns the newest frame."""

    def __init__(self, source: Source, open_capture: Callable = cv2.VideoCapture,
                 resolver: Callable[[str, int], str] = resolve_page,
                 retry_seconds: float = 2.0, max_retry_seconds: float = 30.0,
                 log: Callable[[str], None] = print):
        self.source, self.open_capture, self.resolver = source, open_capture, resolver
        self.retry, self.max_retry, self.log = retry_seconds, max_retry_seconds, log
        self._frame, self._seq, self._lock = None, 0, threading.Condition()
        self._stop = threading.Event()
        self.reconnects = 0
        self.cap = None
        self._open()
        self.fps = (self.cap.get(cv2.CAP_PROP_FPS) if self.cap is not None else 0) or 25.0
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _open(self) -> bool:
        if self.cap is not None:
            self.cap.release()
        self.cap = self.open_capture(self.source.target)
        return bool(self.cap is not None and self.cap.isOpened())

    def _loop(self):
        delay = self.retry
        while not self._stop.is_set():
            ok, frame = (self.cap.read() if self.cap is not None else (False, None))
            if ok:
                delay = self.retry
                with self._lock:
                    self._frame, self._seq = frame, self._seq + 1
                    self._lock.notify_all()
                continue
            # stream dropped: wait, re-resolve the page if needed, reconnect
            self.reconnects += 1
            self.log(f"[stream] connection lost – reconnecting in {delay:.0f} s")
            if self._stop.wait(delay):
                break
            delay = min(delay * 2, self.max_retry)
            try:
                if self.source.page_url:
                    self.source.target = self.resolver(self.source.page_url, 1080)
                if self._open():
                    self.log("[stream] reconnected")
            except Exception as exc:  # keep trying; never crash the detector
                self.log(f"[stream] reconnect failed: {exc}")

    def read(self, timeout: float = 10.0):
        """Newest frame not returned before; (False, None) if nothing arrives in `timeout` s."""
        with self._lock:
            last = getattr(self, "_last_seq", 0)
            if not self._lock.wait_for(lambda: self._seq > last or self._stop.is_set(), timeout):
                return False, None
            self._last_seq = self._seq
            return self._frame is not None, self._frame

    def release(self):
        self._stop.set()
        with self._lock:
            self._lock.notify_all()
        self._thread.join(timeout=2)
        if self.cap is not None:
            self.cap.release()


class FileFrameReader:
    """Recorded video: every frame in order (so results are repeatable)."""

    def __init__(self, source: Source, open_capture: Callable = cv2.VideoCapture):
        self.cap = open_capture(source.target)
        if not self.cap.isOpened():
            raise SystemExit(f"Cannot open video: {source.target}")
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 25.0
        self.reconnects = 0

    def read(self, timeout: float = 0):
        return self.cap.read()

    def release(self):
        self.cap.release()


def open_reader(source: Source, **kw):
    return LiveFrameReader(source, **kw) if source.live else FileFrameReader(source)
