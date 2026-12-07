"""Cameras watched by the NexGuard computer (📹 Cameras page).

Admins and the chief of security add cameras (this computer's camera, a USB camera or a network
security camera), choose which restricted zones each one watches, and start or stop them. Each
watched camera runs its own `python -m nexguard.detector` child process, with the same settings
and data folder as the server, so its events appear in the dashboard live, labelled with the
camera's name. Several cameras can be watched at the same time.

The list is kept in data/settings/cameras.json. Network camera addresses often contain a password, so
the file is not committed to git and addresses are never shown with their password.
Sources: a camera index of this computer (0–9) or a network camera address (rtsp://, rtsps://,
http://, https://). They are passed as one argument, never through a shell. Cameras that were
being watched when the server stopped are watched again when it starts.
"""
from __future__ import annotations

import atexit
import json
import os
import re
import signal
import subprocess
import sys
import threading
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path

from .secure_store import ROOT, SETTINGS_DIR

CAMERAS_PATH = Path(os.environ.get("NEXGUARD_CAMERAS", SETTINGS_DIR / "cameras.json"))
CAMERA_INDEX = re.compile(r"^[0-9]$")
CAMERA_URL = re.compile(r"^(rtsps?|https?)://[^\s]{1,500}$", re.IGNORECASE)
DEFAULT_CAMERAS = [{"id": "cam-builtin", "name": "Built-in camera", "location": "", "kind": "local",
                    "source": "0", "zones": [], "show": True, "mirror": True, "watching": False}]


def valid_source(source: str) -> bool:
    return bool(CAMERA_INDEX.match(source) or CAMERA_URL.match(source))


def source_label(source: str) -> str:
    if CAMERA_INDEX.match(source):
        return "this computer's camera" if source == "0" else f"camera {int(source) + 1} of this computer (USB or iPhone)"
    return f"network camera {_host(source)}"


def _host(source: str) -> str:
    return re.sub(r"^[a-z]+://(?:[^@/]*@)?", "", source, flags=re.IGNORECASE).split("/")[0]   # no password


def masked_address(source: str) -> str:
    """rtsp://admin:secret@10.0.0.5/stream → rtsp://admin:•••@10.0.0.5/stream"""
    return re.sub(r"^([a-z]+://[^:@/]*):[^@/]*@", r"\1:•••@", source, flags=re.IGNORECASE)


class DetectorProcess:
    """One camera's detector child process and what it reported."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.lines: deque[str] = deque(maxlen=40)
        self.info: dict = {}

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, cmd: list[str], label: str, show: bool, user: str):
        self.lines.clear()
        env = {**os.environ, "PYTHONUNBUFFERED": "1"}
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0   # Windows: CTRL_BREAK stops it
        self.proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, bufsize=1, creationflags=flags)
        self.info = {"source": label, "show": show, "started_by": user,
                     "started_at": datetime.now().isoformat(timespec="seconds"), "events": 0, "alerts": 0,
                     "stopped_by": None}
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc: subprocess.Popen):
        for line in proc.stdout:                       # until the process ends
            line = line.rstrip()
            if not line:
                continue
            self.lines.append(line)
            if line.startswith("[doors] ") and "door(s) found" in line:
                self.info["doors"] = int(line.split()[1])
            if line.startswith(("[ALERT]", "[event]")):
                self.info["events"] += 1
                self.info["alerts"] += line.startswith("[ALERT]")
                self.info["last_event_at"] = datetime.now().isoformat(timespec="seconds")

    def stop(self, user: str | None = None):
        p = self.proc
        if p and p.poll() is None:
            self.info["stopped_by"] = user
            # like Ctrl+C: the detector records who is still in a zone and closes the camera
            p.send_signal(signal.SIGINT if os.name != "nt" else signal.CTRL_BREAK_EVENT)
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=5)

    def status(self) -> dict:
        p = self.proc
        if p is None:
            return {"running": False, "state": "never"}
        code = p.poll()
        out = {"running": code is None, **self.info}
        if code is None:
            out["state"] = "running" if any("NexGuard detector:" in x for x in self.lines) else "starting"
            last_stream = next((x for x in reversed(self.lines) if x.startswith("[stream]")), "")
            if last_stream and "reconnected" not in last_stream:   # the camera does not answer (yet)
                out["message"] = "The camera does not answer. NexGuard keeps trying; check that it is on and the address is right."
        else:
            out["state"] = "stopped" if (self.info.get("stopped_by") or code == 0) else "failed"
            if out["state"] == "failed":
                out["message"] = self._problem()
        return out

    def _problem(self) -> str:
        """A plain-language reason the detector stopped (no program output shown to officers)."""
        text = "\n".join(self.lines).lower()
        if "could not read" in text or "cannot open" in text or "can't open" in text or "failed to open" in text \
                or "could not open" in text or "not authorized" in text:
            return "The camera could not be opened. Check that it is connected, not used by another app, and that the address is right."
        if "urlopen" in text or "download" in text or "connection" in text:
            return "The AI model could not be downloaded. Check the internet connection and try again."
        if "permission" in text:
            return "This computer did not allow the camera. Allow camera access for the Terminal in System Settings → Privacy & Security → Camera."
        return "The detector stopped unexpectedly. Try again; if it keeps stopping, ask the administrator."


class Cameras:
    """The list of cameras (data/settings/cameras.json) and their running detectors."""

    def __init__(self, data_dir: Path, config_path: Path, access_records_path: Path, path: Path | None = None):
        self.data_dir, self.config_path, self.access_records_path = data_dir, config_path, access_records_path
        self.path = Path(path or CAMERAS_PATH)
        self.lock = threading.RLock()
        self.procs: dict[str, DetectorProcess] = {}
        atexit.register(self.stop_all)

    # ------------------------------------------------------------ the list
    def all(self) -> list[dict]:
        try:
            cams = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(cams, list):
                return cams
        except (OSError, ValueError):
            pass
        return [dict(c) for c in DEFAULT_CAMERAS]

    def _save(self, cams: list[dict]):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cams, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)                       # network addresses may hold a password
        except OSError:
            pass
        tmp.replace(self.path)

    def get(self, cam_id: str) -> dict:
        cam = next((c for c in self.all() if c["id"] == cam_id), None)
        if cam is None:
            raise KeyError("This camera does not exist (any more).")
        return cam

    def _check(self, cams: list[dict], cam: dict):
        if not valid_source(cam["source"]):
            raise ValueError("Choose a camera of this computer, or a camera address starting with rtsp:// or http(s)://")
        if any(c["name"].strip().lower() == cam["name"].strip().lower() and c["id"] != cam["id"] for c in cams):
            raise ValueError(f"There is already a camera called “{cam['name']}”. Choose another name.")

    def add(self, cam: dict) -> dict:
        with self.lock:
            cams = self.all()
            cam = {"id": f"cam-{uuid.uuid4().hex[:8]}", "location": "", "zones": [], "show": True, **cam, "watching": False}
            self._check(cams, cam)
            self._save(cams + [cam])
            return cam

    def update(self, cam_id: str, changes: dict, user: str) -> dict:
        """Changes a camera. A camera being watched restarts with its new settings."""
        with self.lock:
            cams = self.all()
            old = self.get(cam_id)
            cam = {**old, **{k: v for k, v in changes.items() if v is not None}}
            self._check(cams, cam)
            self._save([cam if c["id"] == cam_id else c for c in cams])
            if self.running(cam_id):
                self.procs[cam_id].stop(user)
                self._start(cam, user)
            return cam

    def remove(self, cam_id: str, user: str) -> dict:
        with self.lock:
            cam = self.get(cam_id)
            if cam_id in self.procs:
                self.procs.pop(cam_id).stop(user)
            self._save([c for c in self.all() if c["id"] != cam_id])
            return cam

    # ------------------------------------------------------------ watching
    def running(self, cam_id: str) -> bool:
        p = self.procs.get(cam_id)
        return bool(p and p.running())

    def command(self, cam: dict) -> list[str]:
        cmd = [sys.executable, "-m", "nexguard.detector", "--source", cam["source"], "--data", str(self.data_dir),
               "--config", str(self.config_path), "--access-records", str(self.access_records_path),
               "--camera-id", cam["id"], "--camera-name", cam["name"]]
        if cam.get("zones"):
            cmd += ["--zones", ",".join(cam["zones"])]
        # mirror view (like FaceTime) only for a camera facing you; never for a room / door camera
        cmd += ["--mirror", "on" if cam.get("mirror", cam.get("kind", "local") == "local" and cam["source"] == "0") else "off"]
        return cmd + (["--show"] if cam.get("show", True) else [])

    def _start(self, cam: dict, user: str):
        busy = next((c for c in self.all() if c["id"] != cam["id"] and c["source"] == cam["source"]
                     and self.running(c["id"])), None)
        if busy:
            raise RuntimeError(f"This camera is already watched as “{busy['name']}”.")
        proc = self.procs.setdefault(cam["id"], DetectorProcess())
        proc.start(self.command(cam), source_label(cam["source"]), cam.get("show", True), user)

    def _set_watching(self, cam_id: str, on: bool):
        cams = self.all()
        self._save([{**c, "watching": on} if c["id"] == cam_id else c for c in cams])

    def start(self, cam_id: str, user: str) -> dict:
        with self.lock:
            cam = self.get(cam_id)
            if self.running(cam_id):
                raise RuntimeError("This camera is already being watched.")
            self._start(cam, user)
            self._set_watching(cam_id, True)
            return cam

    def stop(self, cam_id: str, user: str) -> dict:
        with self.lock:
            cam = self.get(cam_id)
            if cam_id in self.procs:
                self.procs[cam_id].stop(user)
            self._set_watching(cam_id, False)
            return cam

    def resume(self):
        """After a server restart: watch again the cameras that were being watched."""
        for cam in self.all():
            if cam.get("watching") and not self.running(cam["id"]):
                try:
                    with self.lock:
                        self._start(cam, "NexGuard (restart)")
                except (RuntimeError, ValueError, OSError) as exc:
                    print(f"[cameras] {cam['name']} not restarted: {exc}", flush=True)

    def stop_all(self):
        for p in list(self.procs.values()):
            try:
                p.stop()
            except Exception:                           # exiting: best effort
                pass

    # ------------------------------------------------------------ what the dashboard sees
    def view(self, cam: dict, full: bool) -> dict:
        p = self.procs.get(cam["id"])
        st = p.status() if p else {"running": False, "state": "never"}
        out = {"id": cam["id"], "name": cam["name"], "location": cam.get("location", ""), "kind": cam["kind"],
               "label": source_label(cam["source"]), "zones": cam.get("zones", []), "show": cam.get("show", True),
               "mirror": cam.get("mirror", cam.get("kind", "local") == "local" and cam["source"] == "0"),
               **{k: v for k, v in st.items() if k != "source"}}
        if full:                                        # for the edit form: never the password
            out["address"] = masked_address(cam["source"]) if cam["kind"] == "network" else ""
            out["index"] = int(cam["source"]) if cam["kind"] == "local" else None
        return out

    def views(self, full: bool) -> list[dict]:
        return [self.view(c, full) for c in self.all()]
