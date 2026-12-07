"""Phone alerts on WhatsApp, for when nobody is looking at the dashboard.

Uses Meta's official WhatsApp Cloud API. An admin connects it in Settings → Alerts: the
WhatsApp number's "Phone number ID", an access token, and the officers' phone numbers.

    python -m nexguard.notify --test        # sends a test message to every phone

The server sends a message (with the entry snapshot) for every new event to review, when an
event is escalated because the person stayed too long, and as a reminder when an event is still
waiting after `reminder_minutes`. Nothing is sent until data/settings/whatsapp.json exists; it holds the
access token, so it is not committed to git. Snapshots show people: set "send_snapshot" to false
to send text only.

WhatsApp delivers free messages only to phones that wrote to the business number in the last
24 hours. For phones that do not, an approved message template (one {{1}} text variable) can be
set: alerts are then sent with the template, which WhatsApp always delivers.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

from .secure_store import SETTINGS_DIR

WHATSAPP_PATH = Path(os.environ.get("NEXGUARD_WHATSAPP", SETTINGS_DIR / "whatsapp.json"))
API = os.environ.get("NEXGUARD_WHATSAPP_API", "https://graph.facebook.com/v23.0")
ICON = {"Escalate": "🚨", "Notify": "🔔", "Request Confirmation": "❓", "Ignore": "ℹ️"}
TEST_TEXT = "✅ NexGuard phone alerts are working. You will get a message on WhatsApp for each new event to review."


class SetupError(Exception):
    pass


def phone_digits(number: str) -> str:
    """'+212 6-12 34 56 78' / '00212612345678' → '212612345678' (country code, digits only)."""
    d = re.sub(r"[^\d]", "", number or "")
    return d[2:] if d.startswith("00") else d


def show_phone(digits: str) -> str:
    return f"+{digits}"


def load_settings() -> dict | None:
    """{access_token, phone_number_id, recipients, send_snapshot, template, template_language,
    business} or None when phone alerts are not set up."""
    try:
        cfg = json.loads(WHATSAPP_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not cfg.get("access_token") or not cfg.get("phone_number_id") or not cfg.get("recipients"):
        return None
    return {"send_snapshot": True, "template": "", "template_language": "en", "business": "", **cfg}


def whatsapp_status(full: bool = False) -> dict:
    """What the dashboard shows. Officers' phone numbers only for admins (full=True)."""
    s = load_settings()
    if not s:
        return {"configured": False}
    out = {"configured": True, "business": s.get("business", ""), "phones": len(s["recipients"])}
    if full:
        out.update(recipients=[show_phone(r) for r in s["recipients"]], send_snapshot=s["send_snapshot"],
                   template=s.get("template", ""), template_language=s.get("template_language", "en"),
                   phone_number_id=s["phone_number_id"])
    return out


# ---------------------------------------------------------------- WhatsApp Cloud API
def _error(exc: urllib.error.HTTPError) -> dict:
    try:
        return json.loads(exc.read()).get("error", {}) or {}
    except (ValueError, OSError):
        return {}


def _request(s: dict, path: str, body: dict | None = None, upload: bytes | None = None, timeout: float = 15) -> dict:
    url = f"{API}/{path}"
    headers = {"Authorization": f"Bearer {s['access_token']}"}
    data = None
    if upload is not None:                    # multipart/form-data with the JPEG
        boundary = uuid.uuid4().hex
        fields = {"messaging_product": "whatsapp", "type": "image/jpeg"}
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k, v in fields.items()]
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="snapshot.jpg"\r\n'
                     "Content-Type: image/jpeg\r\n\r\n".encode() + upload + b"\r\n")
        data = b"".join(parts) + f"--{boundary}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _plain_error(err: dict, to: str = "") -> str:
    code = err.get("code")
    if code == 190:
        return "Meta did not accept the access token (wrong or expired). Copy a new one and connect again."
    if code in (100, 803) and not to:
        return "Meta does not know this Phone number ID. Copy it again from the WhatsApp settings of your Meta app."
    if code == 131030:
        return ("not on the list of numbers allowed to receive messages. "
                "Add it in the Meta app (WhatsApp → API Setup → To).")
    if code in (131026, 131049):
        return "this number cannot receive WhatsApp messages."
    if code in (132000, 132001, 132012):
        return "The message template was not found or does not match: check its name, language and {{1}} variable."
    if code in (4, 80007, 130429, 131048, 131056):
        return "WhatsApp asks to slow down: too many messages. Alerts continue shortly."
    return "WhatsApp refused the message" + (f" ({err.get('message')})" if err.get("message") else ".")


def check_business(s: dict) -> str:
    """The business number's name and number, e.g. 'NexGuard Security (+1 555 0100)'. Raises
    SetupError in plain language if the token or ID is wrong."""
    try:
        d = _request(s, f"{s['phone_number_id']}?fields=display_phone_number,verified_name")
    except urllib.error.HTTPError as exc:
        raise SetupError(_plain_error(_error(exc))) from None
    except (urllib.error.URLError, OSError, ValueError):
        raise SetupError("WhatsApp could not be reached. Check the internet connection.") from None
    name, number = d.get("verified_name") or "", d.get("display_phone_number") or ""
    return f"{name} ({number})" if name and number else name or number or "WhatsApp number"


def _one_line(text: str) -> str:              # template variables may not contain line breaks
    return re.sub(r"\s*\n\s*", " · ", text).strip()[:1000]


def send_to(s: dict, to: str, text: str, media_id: str | None = None) -> str | None:
    """Sends to one phone. Returns None when sent, else a plain-language reason."""
    base = {"messaging_product": "whatsapp", "to": to}
    if s.get("template"):
        body = {**base, "type": "template", "template": {
            "name": s["template"], "language": {"code": s.get("template_language") or "en"},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": _one_line(text)}]}]}}
    elif media_id:
        body = {**base, "type": "image", "image": {"id": media_id, "caption": text[:1024]}}
    else:
        body = {**base, "type": "text", "text": {"preview_url": False, "body": text[:4096]}}
    try:
        _request(s, f"{s['phone_number_id']}/messages", body)
    except urllib.error.HTTPError as exc:
        return _plain_error(_error(exc), to)
    except (urllib.error.URLError, OSError, ValueError):
        return "WhatsApp could not be reached. Check the internet connection."
    if s.get("template") and media_id:        # the picture as well, delivered if the phone wrote recently
        try:
            _request(s, f"{s['phone_number_id']}/messages", {**base, "type": "image", "image": {"id": media_id}})
        except (urllib.error.URLError, OSError, ValueError):
            pass
    return None


def send_all(text: str, photo: bytes | None = None, settings: dict | None = None) -> list[dict]:
    """Sends to every phone: [{to, ok, error}]."""
    s = settings or load_settings()
    if not s:
        return []
    media_id = None
    if photo is not None and s.get("send_snapshot", True):
        try:
            media_id = _request(s, f"{s['phone_number_id']}/media", upload=photo).get("id")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"[whatsapp] picture not uploaded: {exc}", flush=True)   # the text is still sent
    out = []
    for to in s["recipients"]:
        err = send_to(s, to, text, media_id)
        if err:
            print(f"[whatsapp] not sent to {show_phone(to)}: {err}", flush=True)
        out.append({"to": show_phone(to), "ok": err is None, "error": err})
    return out


def send(text: str, photo: bytes | None = None, settings: dict | None = None) -> bool:
    return any(r["ok"] for r in send_all(text, photo, settings))


def save_settings(cfg: dict) -> None:
    WHATSAPP_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    try:
        os.chmod(WHATSAPP_PATH, 0o600)            # the token sends messages in the company's name: owner only
    except OSError:
        pass


# ---------------------------------------------------------------- what is sent, and when
def _when(e: dict) -> str:
    return e["timestamp"][11:16] if len(e["timestamp"]) >= 16 else e["timestamp"]


def event_text(e: dict, kind: str = "new", waited_min: int = 0) -> str:
    rec = e["recommendation"]
    head = {"new": f"{ICON.get(rec, '')} *NexGuard: {rec}*",
            "escalated": "🚨 *NexGuard: now Escalate* (stayed too long)",
            "reminder": f"⏰ *NexGuard reminder:* waiting {waited_min} min for a decision"}[kind]
    where = f" · {e['camera']}" if e.get("camera") else ""
    if e.get("direction"):
        where = (" · ⬆ going IN" if e["direction"] == "in" else " · ⬇ coming OUT") + where
    stay = f"\nTime in zone: {round(e['staySeconds'])} s" if e.get("staySeconds") is not None else ""
    return f"{head}\nPerson in {e['zoneName']} at {_when(e)}{where}{stay}\n{e['reason']}"


class PhoneAlerts:
    """Watches the events (as the dashboard sees them) and sends what is new. `events` returns
    the API view of all events; `snapshot(event)` returns the entry JPEG or None."""

    def __init__(self, events: Callable[[], list[dict]], snapshot: Callable[[dict], bytes | None],
                 reminder_minutes: Callable[[], float]):
        self.events, self.snapshot, self.reminder_minutes = events, snapshot, reminder_minutes
        self.seen: set[str] | None = None            # filled on the first check: no flood at startup
        self.escalated: set[str] = set()
        self.reminded: dict[str, float] = {}
        self.outbox: queue.Queue = queue.Queue()
        threading.Thread(target=self._sender, daemon=True).start()

    def _sender(self):
        while True:
            text, photo = self.outbox.get()
            try:
                send(text, photo)
            except Exception as exc:                 # never stop sending
                print("[whatsapp] error:", exc, flush=True)

    @staticmethod
    def _wanted(e: dict) -> bool:
        return e["category"] == "human" and e["status"] != "resolved" and e["recommendation"] != "Ignore"

    def check(self, now: float | None = None) -> list[tuple[str, str]]:
        """Queue the messages due now; returns [(kind, event id)] (for tests)."""
        now = time.time() if now is None else now
        events = self.events()
        out = []
        if self.seen is None:
            self.seen = {e["id"] for e in events}
            self.escalated = {e["id"] for e in events if e["recommendation"] == "Escalate"}
            return out
        minutes = self.reminder_minutes() or 0
        for e in sorted(events, key=lambda e: e["timestamp"]):
            if e["id"] not in self.seen:
                self.seen.add(e["id"])
                if e["recommendation"] == "Escalate":
                    self.escalated.add(e["id"])
                if self._wanted(e):
                    out.append(("new", e["id"]))
                    self.outbox.put((event_text(e), self.snapshot(e)))
                continue
            if e["recommendation"] == "Escalate" and e["id"] not in self.escalated:
                self.escalated.add(e["id"])
                if self._wanted(e):
                    out.append(("escalated", e["id"]))
                    self.outbox.put((event_text(e, "escalated"), None))
            if minutes > 0 and e["status"] == "pending" and self._wanted(e):
                try:
                    at = datetime.fromisoformat(e.get("recordedAt") or e["timestamp"]).timestamp()
                except ValueError:
                    continue
                last = self.reminded.get(e["id"])
                if now - at >= minutes * 60 and (last is None or now - last >= minutes * 60):
                    self.reminded[e["id"]] = now
                    out.append(("reminder", e["id"]))
                    self.outbox.put((event_text(e, "reminder", int((now - at) // 60)), None))
        return out


def main():
    p = argparse.ArgumentParser(description="NexGuard phone alerts (WhatsApp)")
    p.add_argument("--test", action="store_true", help="send a test message to every phone")
    args = p.parse_args()
    if args.test:
        results = send_all(TEST_TEXT)
        if not results:
            raise SystemExit("Not set up: connect WhatsApp in the dashboard (Settings → Alerts).")
        for r in results:
            print(f"{r['to']}: {'sent' if r['ok'] else r['error']}")
        raise SystemExit(0 if any(r["ok"] for r in results) else 1)
    p.print_help()


if __name__ == "__main__":
    main()
