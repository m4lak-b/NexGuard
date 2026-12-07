"""Admin and chief of security: zone settings, timings, work time, history, audit log, retention."""
from __future__ import annotations

from datetime import datetime

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse

from ..decision_engine import access_rule_text, work_time_active, work_time_rule, work_time_settings
from .. import changelog, doors, notify
from ..api_models import WorkTimeIn, SettingsIn


def register(app: FastAPI, ctx) -> None:
    """Adds these routes to the app. `ctx` holds what the parts of the server share (see server.create_app)."""
    store, config, save_config, config_lock = ctx.store, ctx.config, ctx.save_config, ctx.config_lock
    current_user, admin_only, high_rank = ctx.current_user, ctx.admin_only, ctx.high_rank

    # ---------------------------------------------------------------- admin
    TIMING = {"stay_escalate_seconds": 60, "second_snapshot_seconds": 2, "reminder_minutes": 5}

    @app.get("/api/admin/settings")
    def get_settings(user: dict = Depends(admin_only)):
        cfg = config()
        return {"zones": cfg["zones"], "retention_days": cfg.get("retention_days", 30),
                **{k: cfg.get(k, v) for k, v in TIMING.items()}}

    @app.put("/api/admin/settings")
    def put_settings(body: SettingsIn, user: dict = Depends(admin_only)):
        with config_lock:
            cfg = config()
            before = {"zones": cfg["zones"], "retention_days": cfg.get("retention_days", 30)}
            cfg["zones"] = [z.model_dump() for z in body.zones]
            cfg["retention_days"] = body.retention_days
            for k in TIMING:
                if getattr(body, k) is not None:
                    before[k] = cfg.get(k, TIMING[k])
                    cfg[k] = getattr(body, k)
            save_config(cfg)
        store.append("settings.log", {"changed_by": user["username"],
                                      "changed_at": datetime.now().isoformat(timespec="seconds"),
                                      "before": before, "after": {"zones": cfg["zones"], "retention_days": body.retention_days,
                                                                  **{k: cfg[k] for k in TIMING if k in before}}})
        return {"zones": cfg["zones"], "retention_days": body.retention_days,
                **{k: cfg.get(k, v) for k, v in TIMING.items()}}

    @app.put("/api/admin/work-time")
    def set_work_time(body: WorkTimeIn, user: dict = Depends(high_rank)):
        """👷 Work time: while switched on and inside its schedule, people in a zone during its
        permitted hours are not reported (employees at work); in zones that allow staff during
        work time, also outside their own permitted hours. Switching it off works at any time,
        also during work hours. Applies at once to browser cameras and the Python detector."""
        with config_lock:
            cfg = config()
            before = work_time_settings(cfg)
            wt = {**before, "enabled": body.enabled,
                  **{k: getattr(body, k) for k in ("start", "end", "days") if getattr(body, k) is not None}}
            cfg["work_time"] = wt
            cfg.pop("work_time_mode", None)               # replaced by work_time.enabled
            save_config(cfg)
        record = {"type": "work_time_changed", "username": user["username"],
                  "changed_at": datetime.now().isoformat(timespec="seconds"), "enabled": body.enabled}
        if (wt["start"], wt["end"], wt["days"]) != (before["start"], before["end"], before["days"]):
            record["schedule"] = {"start": wt["start"], "end": wt["end"], "days": wt["days"]}
        store.append("maintenance.log", record)
        return work_time_view(wt)

    def work_time_view(wt: dict) -> dict:
        now = datetime.now()
        return {"work_time": {**wt, "active_now": work_time_active(now, {"work_time": wt})},
                "work_time_mode": wt["enabled"]}

    @app.get("/api/changes")
    def change_log(user: dict = Depends(high_rank)):
        """📜 Every change to the set-up, in plain words (admin and chief of security)."""
        return JSONResponse(changelog.build(store.read("settings.log"), store.read("maintenance.log"),
                                            store.read("accounts.log"), config()))

    @app.get("/api/admin/settings/history")
    def settings_history(user: dict = Depends(admin_only)):
        return [{"changed_by": r["changed_by"], "changed_at": r["changed_at"],
                 "zones": len(r["after"]["zones"]), "retention_days": r["after"]["retention_days"]}
                for r in reversed(store.read("settings.log"))]

    @app.get("/api/audit")
    def audit(user: dict = Depends(admin_only)):
        entries = []
        for event in store.read("events.log"):
            entries.append({
                "type": "event_created",
                "timestamp": event.get("recorded_at", event.get("timestamp", "")),
                "actor": event.get("source", "system"),
                "event_id": event["event_id"],
                "summary": f"{event['category']} detected in {event['zone_name']}",
                "details": {
                    "zone_id": event["zone_id"],
                    "detected_class": event["detected_class"],
                    "recommendation": event["recommendation"],
                    "reason": event["reason"],
                },
            })
        for decision in store.read("decisions.log"):
            entries.append({
                "type": "decision",
                "timestamp": decision.get("decided_at", ""),
                "actor": decision.get("reviewer", "unknown"),
                "event_id": decision["event_id"],
                "summary": f"{decision['status']}: {decision.get('final_decision') or 'on hold'}",
                "details": decision,
            })
        for change in store.read("settings.log"):
            entries.append({
                "type": "settings_changed",
                "timestamp": change.get("changed_at", ""),
                "actor": change.get("changed_by", "unknown"),
                "event_id": None,
                "summary": "Restricted-zone settings updated",
                "details": {"before": change.get("before"), "after": change.get("after")},
            })
        for change in store.read("maintenance.log"):
            kind = change.get("type", "events_cleared")
            sched = change.get("schedule")
            summary = {
                "work_time_changed": ("Work time switched ON" if change.get("enabled") else "Work time switched OFF")
                + (f"; schedule {sched['start']}–{sched['end']}" if sched else ""),
                "phone_alerts_changed": "Phone alerts (WhatsApp) " + ("set up" if change.get("enabled") else "turned off"),
                "detector_started": f"Security-camera detector started ({change.get('source', '')})",
                "detector_stopped": "Security-camera detector stopped",
                "camera_added": f"Camera added: {change.get('camera', '')}",
                "camera_problem": f"Camera problem: {change.get('camera', '')}: {change.get('message', '')}",
                "daily_report_sent": f"Daily report of {change.get('day', '')} sent on WhatsApp",
                "report_schedule_changed": "Daily report " + (f"sent every day at {change.get('time')}" if change.get("enabled") else "no longer sent automatically"),
                "floor_plan_changed": "Floor plan picture changed",
                "camera_changed": f"Camera changed: {change.get('camera', '')}",
                "camera_removed": f"Camera removed: {change.get('camera', '')}",
                "camera_started": f"Camera started watching: {change.get('camera', '')}",
                "camera_stopped": f"Camera stopped watching: {change.get('camera', '')}",
            }.get(kind, f"Events to review cleared: {change.get('deleted_events', 0)} undecided events deleted")
            entries.append({
                "type": kind,
                "timestamp": change.get("changed_at", ""),
                "actor": change.get("username", "unknown"),
                "event_id": None,
                "summary": summary,
                "details": change,
            })
        for change in store.read("accounts.log"):
            entries.append({
                "type": change.get("type", "account_changed"),
                "timestamp": change.get("changed_at", ""),
                "actor": change.get("username", "unknown"),
                "event_id": None,
                "summary": "Password changed; the user's other sessions were logged out",
                "details": change,
            })
        return JSONResponse(sorted(entries, key=lambda entry: entry["timestamp"], reverse=True))

    @app.get("/api/settings")
    def settings(user: dict = Depends(current_user)):
        cfg = config()
        return {"retention_days": cfg.get("retention_days", 30),
                **work_time_view(work_time_settings(cfg)),
                "reminder_minutes": cfg.get("reminder_minutes", 5),
                "stay_escalate_seconds": cfg.get("stay_escalate_seconds", 60),
                "second_snapshot_seconds": cfg.get("second_snapshot_seconds", 2),
                "whatsapp": notify.whatsapp_status(full=user["role"] == "admin"),
                "auto_doors": doors.auto_door_settings(cfg),
                "work_time_changed": next(({"by": r.get("username"), "at": r.get("changed_at")}
                                           for r in reversed(store.read("maintenance.log"))
                                           if r.get("type") == "work_time_changed"), None),
                "zones": [{"id": z["id"], "name": z["name"], "polygon": z["polygon"],
                           "permitted_hours": z.get("permitted_hours", []),
                           "requires_access_record": z.get("requires_access_record", True),
                           "animal_response": z.get("animal_response", "Notify"),
                           "kind": z.get("kind", "area"),
                           "work_time_allowed": z.get("work_time_allowed", True),
                           "work_time_rule": work_time_rule(z),
                           "door_direction": z.get("door_direction", "in"),
                           "accessRule": access_rule_text(z)}
                          for z in cfg["zones"]]}
