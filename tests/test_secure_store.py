"""Encrypted storage tests: incremental reading of the append-only logs (the dashboard polls
every 2 s while the detector appends from another process), tamper reporting (NFR8) and safe
snapshot file names (NFR6).

Run from the project folder:  python -m pytest tests -v
"""
import tempfile
from pathlib import Path

import pytest

from nexguard.secure_store import SecureStore


def rec(i):
    return {"event_id": f"EVT-S-{i:03d}", "n": i}


@pytest.fixture()
def data():
    return Path(tempfile.mkdtemp())


def test_reader_sees_records_appended_by_another_process(data):
    server, detector = SecureStore(data), SecureStore(data)     # same key, separate caches
    detector.append("events.log", rec(1))
    assert [r["n"] for r in server.read("events.log")] == [1]
    detector.append("events.log", rec(2))
    detector.append("events.log", rec(3))
    assert [r["n"] for r in server.read("events.log")] == [1, 2, 3]
    assert server.read("missing.log") == []


def test_line_still_being_written_is_read_once_complete(data):
    store = SecureStore(data)
    store.append("events.log", rec(1))
    token = store.fernet.encrypt(b'{"event_id": "EVT-S-002", "n": 2}')
    with open(data / "events.log", "ab") as f:              # writer is half-way through a line
        f.write(token[:40])
    assert [r["n"] for r in store.read("events.log")] == [1]
    with open(data / "events.log", "ab") as f:
        f.write(token[40:] + b"\n")
    assert [r["n"] for r in store.read("events.log")] == [1, 2]
    assert store.unreadable_records("events.log") == 0      # the half line never counted as damage


def test_retention_rewrite_is_detected(data):
    server, other = SecureStore(data), SecureStore(data)
    for i in range(5):
        other.append("events.log", rec(i))
    assert len(server.read("events.log")) == 5
    other._rewrite("events.log", [rec(3), rec(4)])          # e.g. retention run elsewhere
    assert [r["n"] for r in server.read("events.log")] == [3, 4]
    other.append("events.log", rec(5))
    assert [r["n"] for r in server.read("events.log")] == [3, 4, 5]


def test_file_edited_in_place_is_read_again_from_the_start(data):
    store = SecureStore(data)
    for i in range(3):
        store.append("events.log", rec(i))
    store.read("events.log")
    before = (data / "events.log").read_bytes()
    lines = before.splitlines(keepends=True)
    new_last = store.fernet.encrypt(b'{"event_id": "EVT-S-009", "n": 9}') + b"\n"
    assert len(new_last) == len(lines[2])                  # same size, same file: only content differs
    with open(data / "events.log", "r+b") as f:
        f.write(b"".join(lines[:2]) + new_last)
    assert (data / "events.log").stat().st_size == len(before)
    assert [r["n"] for r in store.read("events.log")] == [0, 1, 9]


def test_tampered_record_is_skipped_and_reported(data, capsys):
    store = SecureStore(data)
    store.append("decisions.log", rec(1))
    with open(data / "decisions.log", "a") as f:
        f.write("gAAAAAforged-record-without-the-key\n")
    store.append("decisions.log", rec(2))
    assert [r["n"] for r in store.read("decisions.log")] == [1, 2]
    assert store.unreadable_records("decisions.log") == 1
    assert "unreadable record" in capsys.readouterr().err


def test_records_returned_are_copies(data):
    store = SecureStore(data)
    store.append("events.log", rec(1))
    store.read("events.log")[0]["n"] = 999
    assert store.read("events.log")[0]["n"] == 1


@pytest.mark.parametrize("bad_id", ["../../config/users", "a/b", "", ".hidden", "x" * 81])
def test_snapshot_ids_cannot_escape_the_snapshot_folder(data, bad_id):
    store = SecureStore(data)
    with pytest.raises(ValueError):
        store.save_snapshot(bad_id, b"\xff\xd8\xff\xd9")
    assert list(store.snap_dir.iterdir()) == []
