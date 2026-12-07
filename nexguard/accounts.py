"""Accounts: users, roles, password hashing, the demo accounts and the login limiter."""
from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import math
import os
import secrets
import threading
import time
from pathlib import Path


from .secure_store import SETTINGS_DIR


USERS_PATH = Path(os.environ.get("NEXGUARD_USERS", SETTINGS_DIR / "users.json"))
SESSION_HOURS = 8
COOKIE = "nexguard_session"
DEMO_PASSWORDS = {"officer1": "officer123", "admin": "admin123", "chief1": "chief123"}
ROLES = ("officer", "chief", "admin")       # chief = chief of security
HIGH_RANKS = {"admin", "chief"}             # may switch work time and manage / start / stop cameras
DEMO_ROLES = {"officer1": "officer", "admin": "admin", "chief1": "chief"}
MAX_FAILED_LOGINS = 5              # per account, within LOCKOUT_SECONDS
MAX_FAILED_LOGINS_PER_CLIENT = 20  # per IP address (stops guessing across many accounts)
LOCKOUT_SECONDS = 300
_users_lock = threading.RLock()


# ======================================================================== users
def hash_password(pw: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000)
    return f"pbkdf2_sha256$200000${salt.hex()}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, iters, salt, digest = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(dk.hex(), digest)
    except ValueError:
        return False


def load_users() -> dict:
    with _users_lock:
        if not USERS_PATH.exists():          # first run: demo accounts (change them!)
            _write_users({name: {"password": hash_password(pw), "role": DEMO_ROLES[name]}
                          for name, pw in DEMO_PASSWORDS.items()})
            print("Created demo accounts officer1/officer123, chief1/chief123 and admin/admin123 – change them "
                  "in the dashboard or with: python -m nexguard.server --add-user <name> --role <officer|chief|admin>")
        return json.loads(USERS_PATH.read_text(encoding="utf-8"))


def _write_users(users: dict) -> None:
    tmp = USERS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(users, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)                 # password hashes: owner only
    except OSError:
        pass
    tmp.replace(USERS_PATH)                  # atomic: never a half-written users file


def set_password(name: str, pw: str, role: str | None = None) -> None:
    with _users_lock:
        users = load_users()
        old = users.get(name, {})
        users[name] = {"password": hash_password(pw), "role": role or old.get("role", "officer")}
        _write_users(users)


def ensure_chief_account() -> None:
    """Projects created before the chief-of-security rank get the demo account chief1/chief123,
    once, if nobody has that rank yet."""
    with _users_lock:
        users = load_users()
        if not any(u.get("role") == "chief" for u in users.values()) and "chief1" not in users:
            users["chief1"] = {"password": hash_password(DEMO_PASSWORDS["chief1"]), "role": "chief"}
            _write_users(users)
            print("Added the chief-of-security demo account chief1/chief123 (change its password).")


def uses_demo_password(name: str, users: dict | None = None) -> bool:
    u = (users or load_users()).get(name)
    return bool(u and name in DEMO_PASSWORDS and verify_password(DEMO_PASSWORDS[name], u["password"]))


def add_user(name: str, role: str):
    pw = getpass.getpass(f"Password for {name}: ")
    if len(pw) < 8:
        raise SystemExit("Password must have at least 8 characters.")
    set_password(name, pw, role)
    print(f"Saved user '{name}' with role '{role}'. Their existing sessions are logged out.")


class LoginLimiter:
    """Counts wrong passwords per account and per client; too many in LOCKOUT_SECONDS -> locked."""

    def __init__(self, clock=time.time):
        self.clock, self._fails, self._lock = clock, {}, threading.Lock()
        self._next_sweep = 0.0

    def _recent(self, key: str) -> list[float]:
        """Recent failures for `key`. Reading never stores anything, so trying endless made-up
        usernames can't fill the server's memory."""
        now = self.clock()
        if now >= self._next_sweep:                 # once a minute, forget expired entries
            self._next_sweep = now + 60
            for k in [k for k, ts in self._fails.items() if ts[-1] <= now - LOCKOUT_SECONDS]:
                del self._fails[k]
        return [t for t in self._fails.get(key, ()) if t > now - LOCKOUT_SECONDS]

    def retry_after(self, username: str, client: str) -> int:
        """Seconds until a login may be tried again (0 = allowed now)."""
        with self._lock:
            wait = 0.0
            for key, limit in ((f"user:{username.lower()}", MAX_FAILED_LOGINS),
                               (f"ip:{client}", MAX_FAILED_LOGINS_PER_CLIENT)):
                fails = self._recent(key)
                if len(fails) >= limit:
                    wait = max(wait, fails[-limit] + LOCKOUT_SECONDS - self.clock())
            return math.ceil(wait)

    def failed(self, username: str, client: str) -> None:
        with self._lock:
            for key in (f"user:{username.lower()}", f"ip:{client}"):   # only real failed attempts are stored
                self._fails[key] = self._recent(key) + [self.clock()]

    def succeeded(self, username: str) -> None:
        with self._lock:
            self._fails.pop(f"user:{username.lower()}", None)
