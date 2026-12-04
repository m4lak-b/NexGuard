"""Encrypted storage for events, decisions and evidence images (SRD NFR6, NFR8, NFR9).

Everything NexGuard stores on disk goes through this module:
  data/events.log      – one encrypted JSON record per entry event (detector writes)
  data/decisions.log   – append-only, encrypted audit log of human decisions (server writes)
  data/snapshots/*.enc – encrypted evidence images
  data/secret.key      – the encryption key (created on first run; keep it private)

Encryption: Fernet (AES-128-CBC + HMAC-SHA256) from the `cryptography` package.

Reading is incremental: the logs are append-only, so `read()` remembers how far it got and
only decrypts lines added since the last call. The dashboard refreshes on live event-stream
updates, so reads stay fast even with a month of events. A rewritten file (retention) is
detected and read again from the start.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = Path(os.environ.get("NEXGUARD_DATA", ROOT / "data"))
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")   # event ids used in file names

_lock = threading.Lock()
_TAIL = 64                         # bytes before the read position used to detect rewrites


@dataclass
class _LogCache:
    inode: int = -1
    offset: int = 0                # bytes consumed (always just after a newline)
    tail: bytes = b""              # the _TAIL bytes before `offset`, to detect in-place edits
    records: list = field(default_factory=list)
    unreadable: int = 0


class SecureStore:
    def __init__(self, data_dir: str | Path = DEFAULT_DATA_DIR):
        self.dir = Path(data_dir)
        self.snap_dir = self.dir / "snapshots"
        self.snap_dir.mkdir(parents=True, exist_ok=True)
        self.fernet = Fernet(self._load_or_create_key())
        self._cache: dict[str, _LogCache] = {}
        self._cache_lock = threading.Lock()

    # -- key ----------------------------------------------------------------
    def _load_or_create_key(self) -> bytes:
        key_path = self.dir / "secret.key"
        if not key_path.exists():
            key_path.write_bytes(Fernet.generate_key())
            try:
                os.chmod(key_path, 0o600)
            except OSError:
                pass
        return key_path.read_bytes()

    # -- records (append-only encrypted JSON lines) --------------------------
    def append(self, log_name: str, record: dict) -> None:
        token = self.fernet.encrypt(json.dumps(record).encode()).decode()
        with _lock, open(self.dir / log_name, "a", encoding="utf-8") as f:
            f.write(token + "\n")

    def read(self, log_name: str) -> list[dict]:
        """All records in the log, oldest first. Only lines added since the last call are
        decrypted. Each record is a fresh copy, so callers may change it freely."""
        path = self.dir / log_name
        with self._cache_lock:
            try:
                st = path.stat()
            except FileNotFoundError:
                self._cache.pop(log_name, None)
                return []
            c = self._cache.get(log_name)
            with open(path, "rb") as f:
                if c is None or not self._still_valid(f, c, st):
                    c = self._cache[log_name] = _LogCache(inode=st.st_ino)
                f.seek(c.offset)
                chunk = f.read(max(0, st.st_size - c.offset))
            end = chunk.rfind(b"\n") + 1          # never consume a line still being written
            if end:
                bad = 0
                for line in chunk[:end].splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        c.records.append(json.loads(self.fernet.decrypt(line)))
                    except (InvalidToken, ValueError):
                        bad += 1          # wrong key / damaged or tampered line: never crash
                if bad:
                    c.unreadable += bad
                    print(f"[secure_store] WARNING: {bad} unreadable record(s) in {log_name} "
                          "(wrong key, damaged or tampered); they are skipped.", file=sys.stderr)
                c.tail = (c.tail + chunk[:end])[-_TAIL:]
                c.offset += end
            return [dict(r) for r in c.records]

    @staticmethod
    def _still_valid(f, c: _LogCache, st: os.stat_result) -> bool:
        """True if the file is the same one we read before, with only lines appended."""
        if st.st_ino != c.inode or st.st_size < c.offset:
            return False
        f.seek(c.offset - len(c.tail))
        return f.read(len(c.tail)) == c.tail

    def unreadable_records(self, log_name: str) -> int:
        """How many lines of the log could not be decrypted (0 = intact)."""
        self.read(log_name)
        with self._cache_lock:
            c = self._cache.get(log_name)
            return c.unreadable if c else 0

    def _rewrite(self, log_name: str, records: list[dict]) -> None:
        tmp = self.dir / (log_name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for r in records:
                f.write(self.fernet.encrypt(json.dumps(r).encode()).decode() + "\n")
        os.replace(tmp, self.dir / log_name)
        with self._cache_lock:
            self._cache.pop(log_name, None)

    # -- snapshots -------------------------------------------------------------
    def save_snapshot(self, event_id: str, jpeg: bytes) -> str:
        if not SAFE_ID.match(event_id):              # the id becomes a file name
            raise ValueError(f"unsafe event id for a snapshot: {event_id!r}")
        name = f"{event_id}.jpg.enc"
        (self.snap_dir / name).write_bytes(self.fernet.encrypt(jpeg))
        return name

    def load_snapshot(self, name: str) -> bytes | None:
        path = self.snap_dir / Path(name).name          # no path traversal
        if not path.exists():
            return None
        try:
            return self.fernet.decrypt(path.read_bytes())
        except InvalidToken:
            return None

    def delete_events(self, event_ids: set[str]) -> int:
        """Delete these events, their decisions and their snapshots. Returns how many were deleted."""
        with _lock:
            events = self.read("events.log")
            drop = [e for e in events if e["event_id"] in event_ids]
            if not drop:
                return 0
            self._rewrite("events.log", [e for e in events if e["event_id"] not in event_ids])
            self._rewrite("decisions.log", [d for d in self.read("decisions.log") if d["event_id"] not in event_ids])
            for e in drop:
                if e.get("snapshot"):
                    (self.snap_dir / Path(e["snapshot"]).name).unlink(missing_ok=True)
        return len(drop)

    # -- retention (NFR9) -------------------------------------------------------
    def purge_older_than(self, days: float) -> dict:
        """Delete events, their decisions and snapshots older than `days` (by recorded_at)."""
        cutoff = datetime.now() - timedelta(days=days)
        with _lock:
            events = self.read("events.log")
            keep, drop = [], []
            for e in events:
                when = datetime.fromisoformat(e.get("recorded_at") or e["timestamp"])
                (drop if when < cutoff else keep).append(e)
            if not drop:
                return {"deleted_events": 0}
            dropped = {e["event_id"] for e in drop}
            self._rewrite("events.log", keep)
            decisions = [d for d in self.read("decisions.log") if d["event_id"] not in dropped]
            self._rewrite("decisions.log", decisions)
            for e in drop:
                if e.get("snapshot"):
                    (self.snap_dir / Path(e["snapshot"]).name).unlink(missing_ok=True)
        return {"deleted_events": len(drop)}
