"""Phone alerts on WhatsApp: set-up (admin) and the background sender."""
from __future__ import annotations

import threading
import time
from datetime import datetime

from fastapi import Depends, FastAPI, HTTPException

from .. import notify
from ..api_models import WhatsAppIn


def register(app: FastAPI, ctx) -> None:
    """Adds these routes to the app. `ctx` holds what the parts of the server share (see server.create_app)."""
    store, config, admin_only, background = ctx.store, ctx.config, ctx.admin_only, ctx.background
    all_events, cameras, check_cameras, send_report = ctx.all_events, ctx.cameras, ctx.check_cameras, ctx.send_report
    report_due = ctx.report_due

    # ---------------------------------------------------------------- phone alerts set-up (admin)
    def phone_log(user: dict, enabled: bool):
        store.append("maintenance.log", {"type": "phone_alerts_changed", "username": user["username"],
                                         "changed_at": datetime.now().isoformat(timespec="seconds"), "enabled": enabled})

    @app.put("/api/admin/whatsapp")
    def setup_whatsapp(body: WhatsAppIn, user: dict = Depends(admin_only)):
        """Connects WhatsApp (Meta's Cloud API): checks the phone number ID and access token, saves
        them with the officers' phone numbers (data/settings/whatsapp.json, not in git) and sends each
        phone a test message. Token and ID may be left out to keep the saved ones."""
        old = notify.load_settings() or {}
        s = {"access_token": body.access_token or old.get("access_token"),
             "phone_number_id": body.phone_number_id or old.get("phone_number_id"),
             "recipients": body.recipients, "send_snapshot": body.send_snapshot,
             "template": body.template, "template_language": body.template_language or "en"}
        if not s["access_token"] or not s["phone_number_id"]:
            raise HTTPException(422, "Paste the Phone number ID and the access token from your Meta app.")
        same = old and (s["access_token"], s["phone_number_id"]) == (old["access_token"], old["phone_number_id"])
        try:
            s["business"] = old.get("business", "") if same else notify.check_business(s)
        except notify.SetupError as exc:
            raise HTTPException(422, str(exc)) from None
        notify.save_settings(s)
        phone_log(user, True)
        return {**notify.whatsapp_status(full=True), "results": notify.send_all(notify.TEST_TEXT, settings=s)}

    @app.post("/api/admin/whatsapp/test")
    def test_whatsapp(user: dict = Depends(admin_only)):
        if not notify.load_settings():
            raise HTTPException(409, "WhatsApp is not connected.")
        return {"results": notify.send_all(notify.TEST_TEXT)}

    @app.delete("/api/admin/whatsapp")
    def remove_whatsapp(user: dict = Depends(admin_only)):
        notify.WHATSAPP_PATH.unlink(missing_ok=True)
        phone_log(user, False)
        return {"configured": False}

    # ---------------------------------------------------------------- phone alerts (WhatsApp)
    def entry_jpeg(e: dict) -> bytes | None:
        ev = next((x for x in store.read("events.log") if x["event_id"] == e["id"]), None)
        return store.load_snapshot(ev["snapshot"]) if ev and ev.get("snapshot") else None

    app.state.phone_alerts = notify.PhoneAlerts(all_events, entry_jpeg, lambda: config().get("reminder_minutes", 5))

    def phone_alerts_loop():
        n = 0
        while True:
            try:
                if notify.load_settings():          # connected in Settings → Alerts
                    app.state.phone_alerts.check()
                if n % 15 == 0:                     # every 30 s: camera problems and the daily report
                    check_cameras()
                    due = report_due(datetime.now())
                    if due and notify.load_settings():
                        send_report(due, "NexGuard")
            except Exception as exc:                # never stop the server
                print("[whatsapp] error:", exc)
            n += 1
            time.sleep(2)

    if background:
        threading.Thread(target=phone_alerts_loop, daemon=True).start()
        threading.Thread(target=cameras.resume, daemon=True).start()   # cameras watched before a restart
