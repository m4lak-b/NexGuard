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


def test_first_start_makes_the_settings_from_the_example(tmp_path):
    """config/config.json is this installation's own (not in git): made from the example once."""
    import json
    from nexguard.secure_store import ROOT, ensure_config
    path = ensure_config(tmp_path / "config" / "config.json")
    example = json.loads((ROOT / "config" / "config.example.json").read_text())
    assert json.loads(path.read_text()) == example and example["zones"]
    path.write_text('{"zones": []}')
    assert ensure_config(path).read_text() == '{"zones": []}'          # never overwritten


def test_earlier_layout_moves_to_its_place_once(tmp_path):
    """Settings from config/ go to data/settings/, models from the top folder to models/; a copy of the
    demo badge records is removed; nothing is overwritten."""
    import os
    from nexguard.secure_store import migrate_layout
    root, settings, models = tmp_path, tmp_path / "data" / "settings", tmp_path / "models"
    (root / "config").mkdir()
    (root / "config" / "config.json").write_text('{"zones": []}')
    (root / "config" / "users.json").write_text("{}")
    os.chmod(root / "config" / "users.json", 0o600)
    (root / "config" / "access_records.example.json").write_text("[1]")
    (root / "config" / "access_records.json").write_text("[1]")            # the demo copy
    (root / "yolo11n.pt").write_bytes(b"model")
    moved = migrate_layout(root, settings, models, log=lambda m: None)
    assert (settings / "config.json").read_text() == '{"zones": []}' and (settings / "users.json").exists()
    assert oct((settings / "users.json").stat().st_mode & 0o777) == "0o600" and oct(settings.stat().st_mode & 0o777) == "0o700"
    assert not (settings / "access_records.json").exists() and not (root / "config" / "access_records.json").exists()
    assert (models / "yolo11n.pt").read_bytes() == b"model" and not (root / "yolo11n.pt").exists()
    assert len(moved) == 4 and migrate_layout(root, settings, models, log=lambda m: None) == []   # once
    (root / "config" / "config.json").write_text("{}")                      # a stray old file: never overwrites
    migrate_layout(root, settings, models, log=lambda m: None)
    assert (settings / "config.json").read_text() == '{"zones": []}'


def test_models_live_in_the_models_folder(monkeypatch, tmp_path):
    import nexguard.secure_store as ss
    monkeypatch.setattr(ss, "MODELS_DIR", tmp_path / "models")
    assert ss.model_path("yolo11n.pt") == str(tmp_path / "models" / "yolo11n.pt") and (tmp_path / "models").is_dir()
    assert ss.model_path("/elsewhere/my.pt") == "/elsewhere/my.pt"
