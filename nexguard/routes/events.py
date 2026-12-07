"""Events: listing, live updates, browser events, time in zone, video clips and officers' decisions."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from ..decision_engine import (RESPONSES, AccessRecords, EntryEvent, access_rule_text, escalate_long_stay,
                               recommend, should_report_entry, work_time_active, work_time_rule,
                               work_time_settings)
from .. import clips, doors
from ..api_models import MAX_SNAPSHOT_BYTES, NewEvent, StayIn, Decision


def register(app: FastAPI, ctx) -> None:
    """Adds these routes to the app. `ctx` holds what the parts of the server share (see server.create_app)."""
    store, config, write_lock, current_user = ctx.store, ctx.config, ctx.write_lock, ctx.current_user
    admin_only, config_path, access_records_path = ctx.admin_only, ctx.config_path, ctx.access_records_path

    # ---------------------------------------------------------------- events
    def zone_by_id(cfg):
        return {z["id"]: z for z in cfg["zones"]}

    def latest_decisions() -> dict[str, dict]:
        out: dict[str, dict] = {}
        for d in store.read("decisions.log"):       # append-only: last record wins
            out[d["event_id"]] = d
        return out

    def effective(e: dict, d: dict | None, stay: dict | None, cfg: dict) -> tuple[str, str, list]:
        """The AI's response, raised to Escalate once the person stayed longer than
        `stay_escalate_seconds`. A resolved event keeps what the AI said when it was decided."""
        if d and d.get("status") == "resolved":
            return d.get("ai_recommendation") or e["recommendation"], e["reason"], e.get("evidence", [])
        return escalate_long_stay(e["recommendation"], e["reason"], e.get("evidence", []), e["category"],
                                  (stay or {}).get("seconds"), cfg.get("stay_escalate_seconds", 60))

    def to_api(e: dict, d: dict | None, zones: dict, stay: dict | None = None, cfg: dict | None = None,
               clips: set | frozenset = frozenset()) -> dict:
        z = zones.get(e["zone_id"])
        rec, reason, evidence = effective(e, d, stay, cfg or {})
        return {
            "id": e["event_id"], "zoneId": e["zone_id"], "zoneName": e["zone_name"],
            "trackId": e.get("track_id", 0), "category": e["category"],
            "detectedClass": e["detected_class"], "timestamp": e["timestamp"],
            "meanConfidence": e["mean_confidence"], "partiallyVisible": e["partially_visible"],
            "appearedInside": e["appeared_inside"], "recommendation": rec,
            "reason": reason, "evidence": evidence,
            "snapshot": f"/api/snapshots/{e['event_id']}" if e.get("snapshot") else "",
            "snapshot2": f"/api/snapshots/{e['event_id']}?n=2" if (stay or {}).get("snapshot2") else "",
            "clip": f"/api/clips/{e['event_id']}" if e["event_id"] in clips else "",
            "staySeconds": (stay or {}).get("seconds"), "stayState": (stay or {}).get("state"),
            "accessRule": access_rule_text(z) if z else "",
            "latencyMs": e.get("latency_ms"), "source": e.get("source", "camera"),
            "camera": e.get("camera") or ("Live camera" if str(e.get("source", "")).startswith("browser") else ""),
            "direction": e.get("direction") or "",
            "recordedAt": e.get("recorded_at"),
            "status": (d or {}).get("status", "pending"),
            "finalDecision": (d or {}).get("final_decision"),
            "reviewer": (d or {}).get("reviewer"),
            "overrideReason": (d or {}).get("override_reason"),
            "secondGuard": (d or {}).get("second_guard"),
            "decidedAt": (d or {}).get("decided_at"),
        }

    def all_events() -> list[dict]:
        cfg = config()
        zones, decisions, stays, clips = zone_by_id(cfg), latest_decisions(), store.stays(), store.clip_ids()
        return [to_api(e, decisions.get(e["event_id"]), zones, stays.get(e["event_id"]), cfg, clips)
                for e in store.read("events.log")]

    @app.get("/api/events")
    def list_events(user: dict = Depends(current_user)):
        events = all_events()
        # Records are plain JSON already: skip FastAPI's generic encoder for large event lists.
        return JSONResponse(sorted(events, key=lambda e: e["timestamp"], reverse=True))

    @app.get("/api/events/stream")
    async def event_stream(request: Request, user: dict = Depends(current_user)):
        """Notify connected dashboards as soon as either event or decision logs change.

        The detector runs in a separate process, so this watches the shared log files and
        emits a small invalidation message. The dashboard then reloads the authorized API
        response, keeping event data out of the long-lived stream.
        """
        del user
        # the snapshots folder changes when a video clip arrives (a few seconds after its event)
        watched = (store.dir / "events.log", store.dir / "decisions.log", store.dir / "stays.log", store.snap_dir)

        def signature(paths=watched):
            out = []
            for path in paths:
                try:
                    stat = path.stat()
                    out.append((stat.st_mtime_ns, stat.st_size))
                except OSError:
                    out.append((0, 0))
            return tuple(out)

        async def updates():
            last, last_cfg = signature(), signature((config_path(),))
            last_ping = time.monotonic()
            # Read once after connecting to cover an event created between the initial GET
            # and EventSource connection.
            yield "event: change\ndata: {}\n\n"
            while not await request.is_disconnected():
                await asyncio.sleep(0.25)
                current, cfg_now = signature(), signature((config_path(),))
                if cfg_now != last_cfg:               # work time switched, zones edited: show it at once
                    last_cfg = cfg_now
                    yield "event: settings\ndata: {}\n\n"
                    last_ping = time.monotonic()
                if current != last:
                    last = current
                    yield "event: change\ndata: {}\n\n"
                    last_ping = time.monotonic()
                elif time.monotonic() - last_ping >= 15:
                    yield ": keep-alive\n\n"
                    last_ping = time.monotonic()

        return StreamingResponse(
            updates(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )


    # Badge swipes for browser events. A granted swipe authorizes one entry, so the records are
    # kept between requests and reloaded only when the file changes.
    access = {"mtime": None, "records": AccessRecords(None)}

    def access_records() -> AccessRecords:
        try:
            mtime = access_records_path().stat().st_mtime_ns
        except OSError:
            access.update(mtime=None, records=AccessRecords(None))   # access system unavailable
            return access["records"]
        if mtime != access["mtime"]:
            try:
                access.update(mtime=mtime, records=AccessRecords(
                    json.loads(access_records_path().read_text(encoding="utf-8"))))
            except (OSError, ValueError, KeyError, TypeError):
                access.update(mtime=mtime, records=AccessRecords(None))
        return access["records"]

    @app.post("/api/events", status_code=201)
    def add_event(ev: NewEvent, response: Response, user: dict = Depends(current_user)):
        cfg = config()
        zone = zone_by_id(cfg).get(ev.zoneId) or doors.auto_door_zone(cfg, ev.zoneId, ev.zoneName)
        if zone is not None:                # decide with the same rules as the Python detector
            rules = {"badge_window_seconds": 30, "uncertain_confidence": 0.55, **cfg}
            with write_lock:
                records = access_records()
                ts = datetime.fromisoformat(ev.timestamp)
                if not should_report_entry(ev.category, ts, zone, records, rules):
                    response.status_code = 200      # authorized entry: nothing to review
                    work_time = work_time_active(ts, rules) and work_time_rule(zone) == "allowed"
                    wt = work_time_settings(rules)
                    reason = (f"work time ({wt['start']}–{wt['end']}): employees may be in this zone" if work_time
                              else "authorized entry (valid badge, or no badge needed in this zone)")
                    return {"ok": True, "id": ev.id, "reported": False, "reason": reason}
                entry = EntryEvent(event_id=ev.id, zone_id=zone["id"], zone_name=zone["name"], track_id=ev.trackId,
                                   category=ev.category, detected_class=ev.detectedClass, timestamp=ev.timestamp,
                                   mean_confidence=ev.meanConfidence, partially_visible=ev.partiallyVisible,
                                   appeared_inside=ev.appearedInside)
                ev.recommendation, ev.reason, ev.evidence = recommend(entry, zone, records, rules)
            ev.zoneName = zone["name"]
            if zone.get("kind") == "door" and ev.direction:
                way = "Going IN through" if ev.direction == "in" else "Coming OUT through"
                ev.reason = f"{way} {zone['name']}{' (the door was opened)' if ev.doorOpened else ''}. {ev.reason}"
                ev.evidence = ([f"{way.lower()} the door"] + (["the door was opened"] if ev.doorOpened else [])
                               + (["went through the doorway and out of sight"] if ev.vanished else []) + ev.evidence)
        try:
            jpeg = ev.snapshot_jpeg()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if jpeg is not None and len(jpeg) > MAX_SNAPSHOT_BYTES:
            raise HTTPException(413, "Snapshot is too large")
        with write_lock:                    # two uploads of the same event: only one is kept
            if any(e["event_id"] == ev.id for e in store.read("events.log")):
                raise HTTPException(409, "Event already exists")
            snap = store.save_snapshot(ev.id, jpeg) if jpeg else ""
            store.append("events.log", {
                "event_id": ev.id, "zone_id": ev.zoneId, "zone_name": ev.zoneName,
                "track_id": ev.trackId, "category": ev.category, "detected_class": ev.detectedClass,
                "timestamp": ev.timestamp, "mean_confidence": ev.meanConfidence,
                "partially_visible": ev.partiallyVisible, "appeared_inside": ev.appearedInside,
                "recommendation": ev.recommendation, "reason": ev.reason, "evidence": ev.evidence,
                "snapshot": snap, "recorded_at": datetime.now().isoformat(timespec="seconds"),
                "source": f"browser ({user['username']})", "camera": ev.camera.strip() or "Live camera",
                "direction": ev.direction or ""})
        return {"ok": True, "id": ev.id, "reported": True, "recommendation": ev.recommendation, "reason": ev.reason}

    @app.post("/api/admin/events/clear-review")
    def clear_review_queue(user: dict = Depends(admin_only)):
        """Delete every event that has no final decision yet (pending or on hold), with its
        snapshot, e.g. after testing. Resolved events stay in Decision History."""
        with write_lock:
            decisions = latest_decisions()
            undecided = {e["event_id"] for e in store.read("events.log")
                         if (decisions.get(e["event_id"]) or {}).get("status") != "resolved"}
            deleted = store.delete_events(undecided)
            store.append("maintenance.log", {"type": "events_cleared", "username": user["username"],
                                             "changed_at": datetime.now().isoformat(timespec="seconds"),
                                             "deleted_events": deleted})
        return {"deleted_events": deleted}

    @app.post("/api/events/{event_id}/stay")
    def event_stay(event_id: str, body: StayIn, user: dict = Depends(current_user)):
        """How long the event's person has been in the zone (sent by the browser camera while
        they stay), with the second snapshot once. Past `stay_escalate_seconds` the event's
        recommendation becomes Escalate."""
        if not any(e["event_id"] == event_id for e in store.read("events.log")):
            raise HTTPException(404, "Unknown event")
        try:
            jpeg = body.snapshot_jpeg()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if jpeg is not None and len(jpeg) > MAX_SNAPSHOT_BYTES:
            raise HTTPException(413, "Snapshot is too large")
        with write_lock:
            r = store.record_stay(event_id, body.seconds, body.state, jpeg)
        return {"ok": True, "seconds": r["seconds"], "state": r["state"]}

    @app.get("/api/snapshots/{event_id}")
    def snapshot(event_id: str, n: int = 1, user: dict = Depends(current_user)):
        ev = next((e for e in store.read("events.log") if e["event_id"] == event_id), None)
        name = (ev or {}).get("snapshot") if n == 1 else store.stays().get(event_id, {}).get("snapshot2") if ev else None
        data = store.load_snapshot(name) if name else None
        if data is None:
            raise HTTPException(404, "No snapshot")
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    # ---------------------------------------------------------------- event video clips
    @app.post("/api/events/{event_id}/clip", status_code=201)
    async def upload_clip(event_id: str, request: Request, user: dict = Depends(current_user)):
        """The browser camera's clip of an event (5 s before, 10 s after), once."""
        body = await request.body()
        try:
            clips.unpack(body)
        except clips.ClipError as exc:
            raise HTTPException(413 if "too large" in str(exc) else 422, str(exc)) from None
        if not any(e["event_id"] == event_id for e in store.read("events.log")):
            raise HTTPException(404, "Unknown event")
        if event_id in store.clip_ids():
            raise HTTPException(409, "This event already has a clip")
        store.save_clip(event_id, body)
        return {"ok": True}

    @app.get("/api/clips/{event_id}")
    def get_clip(event_id: str, format: str = "", user: dict = Depends(current_user)):
        """The clip for the dashboard's player, or ?format=mp4|webm to download it as a video."""
        data = store.load_clip(event_id)
        if data is None:
            raise HTTPException(404, "No clip for this event")
        if format in ("mp4", "webm"):
            try:
                video = clips.to_video(data, webm=format == "webm")
            except (clips.ClipError, SystemExit, OSError) as exc:
                raise HTTPException(500, f"The video could not be made: {exc}") from None
            return Response(video, media_type=f"video/{format}", headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": f'attachment; filename="NexGuard-{event_id}.{format}"'})
        return Response(data, media_type="application/octet-stream", headers={"Cache-Control": "private, no-store"})

    # ---------------------------------------------------------------- decisions

    @app.post("/api/events/{event_id}/decision")
    def decide(event_id: str, body: Decision, user: dict = Depends(current_user)):
        ev = next((e for e in store.read("events.log") if e["event_id"] == event_id), None)
        if not ev:
            raise HTTPException(404, "Unknown event")
        if body.status == "resolved" and body.finalDecision not in RESPONSES:
            raise HTTPException(422, "A resolved event needs a final decision")
        # what the officer saw: raised to Escalate after a long stay
        ai_rec = effective(ev, latest_decisions().get(event_id), store.stays().get(event_id), config())[0]
        overridden = body.finalDecision and body.finalDecision != ai_rec
        if overridden and not (body.overrideReason or "").strip():
            raise HTTPException(422, "Overriding the AI needs a reason")
        with write_lock:            # two officers deciding at once: the second one gets 409
            prev = latest_decisions().get(event_id)
            if prev and prev["status"] == "resolved":
                raise HTTPException(409, f"Event already resolved by {prev.get('reviewer', 'another officer')}")
            record = {"event_id": event_id, "status": body.status,
                      "ai_recommendation": ai_rec, "final_decision": body.finalDecision,
                      "override_reason": (body.overrideReason or "").strip() or None,
                      "second_guard": (body.secondGuard or "").strip() or None,
                      "reviewer": user["username"], "reviewer_role": user["role"],
                      "decided_at": datetime.now().isoformat(timespec="seconds")}
            store.append("decisions.log", record)
        return record


    # shared with the other parts of the server
    ctx.all_events = all_events
