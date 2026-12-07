"""The daily report: page, WhatsApp, schedule."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from .. import notify, report
from ..api_models import ReportScheduleIn


def register(app: FastAPI, ctx) -> None:
    """Adds these routes to the app. `ctx` holds what the parts of the server share (see server.create_app)."""
    store, config, save_config, config_lock = ctx.store, ctx.config, ctx.save_config, ctx.config_lock
    high_rank, all_events = ctx.high_rank, ctx.all_events

    # ---------------------------------------------------------------- 📄 daily report
    def report_day(day: str | None) -> date:
        try:
            return date.fromisoformat(day) if day else date.today()
        except ValueError:
            raise HTTPException(422, "day must be a date like 2026-11-30") from None

    def daily_report(day: date) -> dict:
        return report.build(day, all_events(), store.read("maintenance.log"))

    def schedule_view(cfg: dict) -> dict:
        return {"enabled": False, "time": "07:00", **cfg.get("daily_report", {})}

    @app.get("/api/reports/daily")
    def get_daily_report(day: Optional[str] = None, user: dict = Depends(high_rank)):
        return {**daily_report(report_day(day)), "schedule": schedule_view(config()),
                "whatsapp": notify.load_settings() is not None}

    @app.get("/api/reports/daily/page", response_class=HTMLResponse)
    def daily_report_page(day: Optional[str] = None, user: dict = Depends(high_rank)):
        return HTMLResponse(report.page(daily_report(report_day(day))), headers={"Cache-Control": "private, no-store"})

    def send_report(day: date, by: str) -> list[dict]:
        results = notify.send_all(report.text(daily_report(day)))
        store.append("maintenance.log", {"type": "daily_report_sent", "username": by, "day": day.isoformat(),
                                         "changed_at": datetime.now().isoformat(timespec="seconds"),
                                         "sent": sum(r["ok"] for r in results)})
        return results

    @app.post("/api/reports/daily/send")
    def send_daily_report(day: Optional[str] = None, user: dict = Depends(high_rank)):
        if not notify.load_settings():
            raise HTTPException(409, "WhatsApp is not connected (Settings → Alerts).")
        return {"results": send_report(report_day(day), user["username"])}

    @app.put("/api/reports/schedule")
    def set_report_schedule(body: ReportScheduleIn, user: dict = Depends(high_rank)):
        with config_lock:
            cfg = config()
            cfg["daily_report"] = {"enabled": body.enabled, "time": body.time}
            save_config(cfg)
        store.append("maintenance.log", {"type": "report_schedule_changed", "username": user["username"],
                                         "changed_at": datetime.now().isoformat(timespec="seconds"),
                                         "enabled": body.enabled, "time": body.time})
        return schedule_view(cfg)

    def report_due(now: datetime) -> date | None:
        """Yesterday's report, once, at the scheduled time (also after a restart later that day)."""
        sch = schedule_view(config())
        if not sch["enabled"] or now.strftime("%H:%M") < sch["time"]:
            return None
        yesterday = (now - timedelta(days=1)).date().isoformat()
        sent = any(m.get("type") == "daily_report_sent" and m.get("day") == yesterday and m.get("username") == "NexGuard"
                   for m in store.read("maintenance.log"))
        return None if sent else date.fromisoformat(yesterday)

    app.state.report_due = report_due


    # shared with the other parts of the server
    ctx.send_report = send_report
    ctx.report_due = report_due
