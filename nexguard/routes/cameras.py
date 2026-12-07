"""Cameras watched by the server, automatic doors, the floor plan, camera problems."""
from __future__ import annotations

import asyncio
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from cryptography.fernet import InvalidToken
from fastapi import Depends, FastAPI, HTTPException, Request, Response

from .. import doors
from ..detector_control import Cameras, source_label
from ..accounts import HIGH_RANKS
from ..api_models import MAX_SNAPSHOT_BYTES, CameraIn, AutoDoorsIn, FloorPlanIn


def register(app: FastAPI, ctx) -> None:
    """Adds these routes to the app. `ctx` holds what the parts of the server share (see server.create_app)."""
    store, config, save_config, config_lock = ctx.store, ctx.config, ctx.save_config, ctx.config_lock
    current_user, admin_only, high_rank, data_dir = ctx.current_user, ctx.admin_only, ctx.high_rank, ctx.data_dir
    config_path, access_records_path = ctx.config_path, ctx.access_records_path

    # ---------------------------------------------------------------- cameras
    cameras = Cameras(Path(data_dir), config_path(), access_records_path())
    app.state.cameras = cameras

    def camera_log(kind: str, user: dict, cam: dict, **extra):
        store.append("maintenance.log", {"type": kind, "username": user["username"], "camera": cam["name"],
                                         "changed_at": datetime.now().isoformat(timespec="seconds"), **extra})

    def camera_call(fn):
        try:
            return fn()
        except KeyError as exc:
            raise HTTPException(404, exc.args[0] if exc.args else "Unknown camera") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from None

    def camera_fields(body: CameraIn, old: dict | None) -> dict:
        known = {z["id"] for z in config()["zones"]}
        if body.kind == "local":
            source = str(body.index)
        else:
            address = body.address.strip()
            keep = old and old["kind"] == "network" and (not address or "•••" in address)
            source = old["source"] if keep else address
            if not source:
                raise HTTPException(422, "Enter the camera's address (it starts with rtsp:// or http).")
        return {"name": body.name, "location": body.location, "kind": body.kind, "source": source,
                "zones": [z for z in body.zones if z in known], "show": body.show,
                "mirror": body.mirror if body.mirror is not None else (body.kind == "local" and source == "0")}

    @app.get("/api/cameras")
    def list_cameras(user: dict = Depends(current_user)):
        high = user["role"] in HIGH_RANKS
        return {"cameras": cameras.views(full=high), "canControl": high}

    @app.post("/api/cameras", status_code=201)
    def add_camera(body: CameraIn, user: dict = Depends(high_rank)):
        cam = camera_call(lambda: cameras.add(camera_fields(body, None)))
        camera_log("camera_added", user, cam)
        return cameras.view(cam, full=True)

    @app.put("/api/cameras/{cam_id}")
    def change_camera(cam_id: str, body: CameraIn, user: dict = Depends(high_rank)):
        old = camera_call(lambda: cameras.get(cam_id))
        cam = camera_call(lambda: cameras.update(cam_id, camera_fields(body, old), user["username"]))
        names = {"name": "name", "location": "location", "kind": "type", "zones": "zones", "show": "live window", "mirror": "mirror view"}
        changes = [f"{label}: {old.get(k) if k != 'zones' else (', '.join(old.get(k) or []) or 'all')} → "
                   f"{cam.get(k) if k != 'zones' else (', '.join(cam.get(k) or []) or 'all')}"
                   for k, label in names.items() if old.get(k) != cam.get(k)]
        if old.get("source") != cam.get("source"):
            changes.append(f"camera: {source_label(old['source'])} → {source_label(cam['source'])}")   # never the password
        camera_log("camera_changed", user, cam, changes=changes)
        return cameras.view(cam, full=True)

    @app.delete("/api/cameras/{cam_id}")
    def remove_camera(cam_id: str, user: dict = Depends(high_rank)):
        cam = camera_call(lambda: cameras.remove(cam_id, user["username"]))
        store.drop_live(cam_id)
        camera_log("camera_removed", user, cam)
        return {"removed": cam_id}

    @app.get("/api/cameras/{cam_id}/frame")
    def camera_frame(cam_id: str, since: int = 0, user: dict = Depends(current_user)):
        """The camera's latest picture with people boxes and zones, for the video wall in Live
        Detection. 204 when there is nothing newer than `since` (X-Frame-Time of the last one).
        Asking for pictures tells the camera's detector that someone is watching."""
        camera_call(lambda: cameras.get(cam_id))
        store.want_live(cam_id)
        got = store.load_live(cam_id)
        if got is None:
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        t, jpeg = got
        age = max(0.0, round(time.time() - t / 1e9, 1))
        headers = {"X-Frame-Time": str(t), "X-Frame-Age": str(age), "Cache-Control": "no-store"}
        if t <= since:
            return Response(status_code=204, headers=headers)
        return Response(jpeg, media_type="image/jpeg", headers=headers)

    @app.post("/api/cameras/{cam_id}/start")
    def start_camera(cam_id: str, user: dict = Depends(high_rank)):
        cam = camera_call(lambda: cameras.start(cam_id, user["username"]))
        camera_log("camera_started", user, cam)
        return cameras.view(cam, full=True)

    @app.post("/api/cameras/{cam_id}/stop")
    def stop_camera(cam_id: str, user: dict = Depends(high_rank)):
        cam = camera_call(lambda: cameras.stop(cam_id, user["username"]))
        store.drop_live(cam_id)
        camera_log("camera_stopped", user, cam)
        return cameras.view(cam, full=True)

    # ---------------------------------------------------------------- 🚪 automatic doors
    door_finder = doors.DoorFinder()
    app.state.door_finder = door_finder

    @app.post("/api/doors/find")
    async def find_doors(request: Request, user: dict = Depends(current_user)):
        """The doors the AI sees in a camera picture (JPEG): [{polygon, box, label, confidence}].
        Used by the browser camera when it starts and by Settings → Find doors in this picture."""
        import numpy as np
        import cv2
        data = await request.body()
        if len(data) > MAX_SNAPSHOT_BYTES * 3 or not data.startswith(b"\xff\xd8"):
            raise HTTPException(422, "Send the camera picture as a JPEG.")
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise HTTPException(422, "The picture could not be read.")
        try:
            found = await asyncio.to_thread(door_finder.find, frame)
        except Exception as exc:                 # no model and no internet the first time
            raise HTTPException(503, "The door finder is not available yet (it needs the internet once to download its model).") from exc
        return {"doors": found, "settings": doors.auto_door_settings(config())}

    @app.put("/api/admin/auto-doors")
    def set_auto_doors(body: AutoDoorsIn, user: dict = Depends(admin_only)):
        with config_lock:
            cfg = config()
            before = doors.auto_door_settings(cfg)
            cfg["auto_doors"] = body.model_dump()
            save_config(cfg)
        store.append("settings.log", {"changed_by": user["username"], "changed_at": datetime.now().isoformat(timespec="seconds"),
                                      "before": {"zones": cfg["zones"], "retention_days": cfg.get("retention_days", 30), "auto_doors": before},
                                      "after": {"zones": cfg["zones"], "retention_days": cfg.get("retention_days", 30), "auto_doors": cfg["auto_doors"]}})
        return doors.auto_door_settings(cfg)

    # ---------------------------------------------------------------- 🗺 floor plan
    PLAN_TYPES = {b"\x89PNG": "image/png", b"\xff\xd8": "image/jpeg", b"RIFF": "image/webp"}
    plan_path = Path(data_dir) / "floorplan.img.enc"

    def plan_type(data: bytes) -> str | None:
        return next((t for magic, t in PLAN_TYPES.items() if data.startswith(magic)), None)

    @app.get("/api/floorplan")
    def get_floorplan(user: dict = Depends(current_user)):
        return {"markers": config().get("floor_plan", {}).get("markers", []), "image": plan_path.exists(),
                "canEdit": user["role"] in HIGH_RANKS}

    @app.get("/api/floorplan/image")
    def floorplan_image(user: dict = Depends(current_user)):
        try:
            data = store.fernet.decrypt(plan_path.read_bytes())
        except (OSError, InvalidToken):
            raise HTTPException(404, "No floor plan") from None
        return Response(data, media_type=plan_type(data) or "application/octet-stream", headers={"Cache-Control": "private, no-store"})

    @app.put("/api/floorplan/image")
    async def upload_floorplan(request: Request, user: dict = Depends(high_rank)):
        data = await request.body()
        if len(data) > 8 * 1024 * 1024:
            raise HTTPException(413, "The plan is too large (8 MB at most).")
        if not plan_type(data):
            raise HTTPException(422, "Upload the plan as a PNG, JPEG or WebP picture.")
        tmp = plan_path.with_name(plan_path.name + ".tmp")
        tmp.write_bytes(store.fernet.encrypt(data))
        os.replace(tmp, plan_path)
        store.append("maintenance.log", {"type": "floor_plan_changed", "username": user["username"],
                                         "changed_at": datetime.now().isoformat(timespec="seconds")})
        return {"image": True}

    @app.put("/api/floorplan")
    def save_floorplan(body: FloorPlanIn, user: dict = Depends(high_rank)):
        with config_lock:
            cfg = config()
            cfg["floor_plan"] = {"markers": [m.model_dump() for m in body.markers]}
            save_config(cfg)
        return {"markers": cfg["floor_plan"]["markers"], "image": plan_path.exists(), "canEdit": True}

    # ---------------------------------------------------------------- camera problems (for the report)
    camera_problems: dict[str, str] = {}

    def check_cameras():
        """Log each camera problem once when it starts (stopped unexpectedly, or no picture)."""
        for c in cameras.views(full=False):
            problem = c.get("message", "") if c["state"] == "failed" or (c["running"] and c.get("message")) else ""
            if problem and camera_problems.get(c["id"]) != problem:
                store.append("maintenance.log", {"type": "camera_problem", "username": "NexGuard", "camera": c["name"],
                                                 "message": problem, "changed_at": datetime.now().isoformat(timespec="seconds")})
            camera_problems[c["id"]] = problem

    app.state.check_cameras = check_cameras

    @app.post("/api/admin/retention")
    def run_retention(days: Optional[float] = None, user: dict = Depends(admin_only)):
        return store.purge_older_than(days if days is not None else config().get("retention_days", 30))

    def retention_loop():
        while True:
            try:
                r = store.purge_older_than(config().get("retention_days", 30))
                if r["deleted_events"]:
                    print(f"[retention] deleted {r['deleted_events']} old events")
            except Exception as exc:          # never stop the server
                print("[retention] error:", exc)
            time.sleep(3600)

    threading.Thread(target=retention_loop, daemon=True).start()


    # shared with the other parts of the server
    ctx.cameras = cameras
    ctx.check_cameras = check_cameras
