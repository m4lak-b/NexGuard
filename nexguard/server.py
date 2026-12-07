"""NexGuard server – connects the camera detector to the officer dashboard.

    python -m nexguard.server                  # http://localhost:8888
    python -m nexguard.server --https          # https://localhost:8443 (self-signed certificate)
    python -m nexguard.server --add-user sara --role officer

What it does
  • Serves the dashboard (dashboard/dist) and a JSON API.
  • Login with roles "officer" and "admin"; every API call except /api/health and
    /api/login needs a valid session (NFR5).
  • Reads detector events, stores officer decisions in an append-only encrypted
    audit log with the logged-in reviewer and time (FR9, FR10, NFR8).
  • Serves evidence images only to logged-in users, decrypting on the fly (NFR6).
  • Deletes data older than `retention_days` every hour (NFR9).
  • Locks an account for a few minutes after repeated wrong passwords, and warns users who
    still use a demo password (NFR5).
"""
from __future__ import annotations

import argparse
import json
import math
import mimetypes
import os
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from .secure_store import DEFAULT_DATA_DIR, ROOT, SETTINGS_DIR, SecureStore, ensure_config, migrate_layout
from types import SimpleNamespace

from .accounts import (COOKIE, DEMO_PASSWORDS, HIGH_RANKS, LOCKOUT_SECONDS, ROLES, SESSION_HOURS, USERS_PATH,
                       LoginLimiter, add_user, ensure_chief_account, hash_password, load_users, set_password,
                       uses_demo_password, verify_password)
from .api_models import Login, PasswordChange
from .tls import LOOPBACK, ensure_cert, listeners, network_addresses
from .routes import admin, alerts, cameras, events, profile, reports

CONFIG_PATH = Path(os.environ.get("NEXGUARD_CONFIG", SETTINGS_DIR / "config.json"))
# badge swipes written by the access-control system (none: NexGuard asks an officer to confirm)
ACCESS_RECORDS_PATH = Path(os.environ.get("NEXGUARD_ACCESS_RECORDS", SETTINGS_DIR / "access_records.json"))
DIST = ROOT / "dashboard" / "dist"

# also used from nexguard.server by scripts and tests (from before the server was split up)
__all__ = ["create_app", "main", "CONFIG_PATH", "ACCESS_RECORDS_PATH", "DIST", "LOCKOUT_SECONDS", "USERS_PATH",
           "LoginLimiter", "hash_password", "load_users", "set_password", "verify_password", "ensure_cert",
           "listeners", "network_addresses"]
# the browser AI files: some systems (Windows) don't know these types, and browsers need application/wasm
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/octet-stream", ".onnx")


# ======================================================================== app
def create_app(data_dir: str | Path = DEFAULT_DATA_DIR, secure_cookies: bool = False,
               background: bool = True) -> FastAPI:
    app = FastAPI(title="NexGuard API", version="1.1.0")
    store = SecureStore(data_dir)
    sessions: dict[str, dict] = {}
    sessions_lock = threading.Lock()
    write_lock = threading.Lock()         # check-then-write steps on events and decisions
    config_lock = threading.Lock()        # read-change-write of config.json
    limiter = LoginLimiter()
    dummy_hash = hash_password(secrets.token_hex(16))   # unknown users cost the same time
    config = lambda: json.loads(CONFIG_PATH.read_text(encoding="utf-8"))  # noqa: E731

    def save_config(cfg: dict):
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)                       # atomic: the detector never reads half a file

    # ---------------------------------------------------------------- security headers
    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")                     # no clickjacking
        h.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
        h.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")               # events never cached
        if request.url.scheme == "https":                           # browsers keep using HTTPS for this site
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    # ---------------------------------------------------------------- auth
    def current_user(request: Request) -> dict:
        token = request.cookies.get(COOKIE) or ""
        with sessions_lock:
            s = sessions.get(token)
            if not s or s["expires"] < time.time():
                sessions.pop(token, None)
                raise HTTPException(401, "Not logged in")
        # the account may have been removed, given a new role or a new password since login
        u = load_users().get(s["username"])
        if not u or u["password"] != s["password_hash"]:
            with sessions_lock:
                sessions.pop(token, None)
            raise HTTPException(401, "Session ended: the account was changed. Please log in again.")
        s["role"] = u["role"]
        s["token"] = token
        return s

    def admin_only(user: dict = Depends(current_user)) -> dict:
        if user["role"] != "admin":
            raise HTTPException(403, "Admin only")
        return user

    def high_rank(user: dict = Depends(current_user)) -> dict:
        if user["role"] not in HIGH_RANKS:
            raise HTTPException(403, "Only an admin or the chief of security can do this")
        return user

    def public_user(s: dict) -> dict:
        p = store.load_profile(s["username"])
        return {"username": s["username"], "role": s["role"], "demoPassword": s["demo_password"],
                "fullName": p.get("full_name", ""), "hasPhoto": store.load_profile_photo(s["username"]) is not None}

    @app.get("/api/health")
    def health():
        return {"ok": True, "service": "nexguard"}

    @app.post("/api/login")
    def login(body: Login, request: Request, response: Response):
        client = request.client.host if request.client else "unknown"
        wait = limiter.retry_after(body.username, client)
        if wait:
            raise HTTPException(429, f"Too many failed logins. Try again in {math.ceil(wait / 60)} "
                                     f"minute{'s' if wait > 60 else ''}.",
                                headers={"Retry-After": str(wait)})
        users = load_users()
        u = users.get(body.username)
        ok = verify_password(body.password, u["password"] if u else dummy_hash)
        if not (u and ok):
            limiter.failed(body.username, client)
            time.sleep(0.5)                                   # slow down guessing
            raise HTTPException(401, "Wrong username or password")
        limiter.succeeded(body.username)
        token = secrets.token_urlsafe(32)
        now = time.time()
        with sessions_lock:
            for t in [t for t, s in sessions.items() if s["expires"] < now]:
                del sessions[t]                               # forget expired sessions
            sessions[token] = {"username": body.username, "role": u["role"],
                               "password_hash": u["password"],
                               "demo_password": DEMO_PASSWORDS.get(body.username) == body.password,
                               "expires": now + SESSION_HOURS * 3600}
            s = sessions[token]
        # over HTTPS the session cookie is never sent over a plain connection
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict",
                            secure=secure_cookies or request.url.scheme == "https", max_age=SESSION_HOURS * 3600)
        return public_user(s)

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        with sessions_lock:
            sessions.pop(request.cookies.get(COOKIE, ""), None)
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    def me(user: dict = Depends(current_user)):
        return public_user(user)

    @app.post("/api/me/password")
    def change_password(body: PasswordChange, request: Request, user: dict = Depends(current_user)):
        client = request.client.host if request.client else "unknown"
        name = user["username"]
        wait = limiter.retry_after(name, client)
        if wait:
            raise HTTPException(429, "Too many wrong passwords. Try again later.",
                                headers={"Retry-After": str(wait)})
        u = load_users().get(name)
        if not u or not verify_password(body.currentPassword, u["password"]):
            limiter.failed(name, client)
            raise HTTPException(403, "Current password is wrong")
        if body.newPassword == body.currentPassword:
            raise HTTPException(422, "The new password must be different from the current one")
        if body.newPassword in DEMO_PASSWORDS.values():
            raise HTTPException(422, "Choose a password that is not a demo password")
        set_password(name, body.newPassword)
        new_hash = load_users()[name]["password"]
        with sessions_lock:                       # log out the user's other sessions
            for t in [t for t, s in sessions.items() if s["username"] == name and t != user["token"]]:
                del sessions[t]
            user.update(password_hash=new_hash, demo_password=False)
        store.append("accounts.log", {"type": "password_changed", "username": name,
                                      "changed_at": datetime.now().isoformat(timespec="seconds"),
                                      "other_sessions_ended": True})
        return public_user(user)


    # ---------------------------------------------------------------- the parts of the server
    # Each part adds its routes; what they share goes through `ctx`.
    ctx = SimpleNamespace(
        store=store, config=config, save_config=save_config, config_lock=config_lock, write_lock=write_lock,
        sessions=sessions, sessions_lock=sessions_lock, limiter=limiter, dummy_hash=dummy_hash,
        current_user=current_user, admin_only=admin_only, high_rank=high_rank,
        data_dir=data_dir, secure_cookies=secure_cookies, background=background,
        config_path=lambda: CONFIG_PATH, access_records_path=lambda: ACCESS_RECORDS_PATH)
    for part in (events, admin, cameras, reports, alerts, profile):     # in this order: later parts use earlier ones
        part.register(app, ctx)

    # ---------------------------------------------------------------- dashboard
    if DIST.exists():
        app.mount("/", StaticFiles(directory=DIST, html=True), name="dashboard")
    else:
        @app.get("/", response_class=HTMLResponse)
        def no_dashboard():
            return "<h2>NexGuard API is running.</h2><p>Build the dashboard: <code>cd dashboard && npm install && npm run build</code></p>"
    return app


def main():
    import asyncio
    import uvicorn
    p = argparse.ArgumentParser(description="NexGuard server")
    p.add_argument("--host", default="127.0.0.1", help="127.0.0.1 (default): this computer only")
    p.add_argument("--port", type=int)
    p.add_argument("--network", action="store_true",
                   help="also open the dashboard to phones and other computers on this network, over HTTPS (port 8443)")
    p.add_argument("--network-port", type=int, default=8443, help="HTTPS port for other devices (with --network)")
    p.add_argument("--https", action="store_true", help="HTTPS also on this computer (self-signed certificate)")
    p.add_argument("--allow-http-on-network", action="store_true",
                   help="NOT recommended: plain HTTP even when other devices can reach the dashboard")
    p.add_argument("--data", default=str(DEFAULT_DATA_DIR))
    p.add_argument("--add-user", metavar="NAME")
    p.add_argument("--role", choices=list(ROLES), default="officer", help="chief = chief of security")
    a = p.parse_args()
    if a.add_user:
        return add_user(a.add_user, a.role)
    migrate_layout()                           # files from the earlier layout move to their place, once
    ensure_config(CONFIG_PATH)                 # first start: this installation's settings, from the example
    ensure_chief_account()
    users = load_users()
    weak = [n for n in DEMO_PASSWORDS if uses_demo_password(n, users)]
    if weak:
        print(f"WARNING: {' and '.join(weak)} still {'uses' if len(weak) == 1 else 'use'} the demo "
              "password. Change it in the dashboard (Change password) before real use.")
    plan = listeners(a.host, a.port, a.https, a.network, a.allow_http_on_network, a.network_port)
    ips = network_addresses() if any(l["tls"] and l["host"] not in LOOPBACK for l in plan) else []
    key, cert = ensure_cert(Path(a.data), ips) if any(l["tls"] for l in plan) else (None, None)
    app = create_app(a.data, secure_cookies=all(l["tls"] for l in plan))
    if a.host not in LOOPBACK and not a.https and not a.allow_http_on_network and not a.network:
        print("Other devices can reach the dashboard, so it uses HTTPS.")
    for l in plan:
        if l["tls"] and l["host"] not in LOOPBACK:
            for ip in ips or ["<this computer's address>"]:
                print(f"NexGuard dashboard for phones and other computers: https://{ip}:{l['port']}"
                      "  (the first time, accept the self-signed certificate)")
        elif l["tls"]:
            print(f"NexGuard dashboard: https://localhost:{l['port']}  (accept the self-signed certificate)")
        else:
            print(f"NexGuard dashboard on this computer: http://localhost:{l['port']}")
    configs = [uvicorn.Config(app, host=l["host"], port=l["port"], log_level="warning",
                              **({"ssl_keyfile": key, "ssl_certfile": cert} if l["tls"] else {})) for l in plan]
    if len(configs) == 1:
        uvicorn.Server(configs[0]).run()
        return

    async def serve_all():
        await asyncio.gather(*(uvicorn.Server(c).serve() for c in configs))
    try:
        asyncio.run(serve_all())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
