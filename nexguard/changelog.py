"""📜 Change log: every change to NexGuard's set-up, in plain words, for the admin and the chief of
security. Built from the append-only logs: settings.log (zones, timings, retention, automatic doors),
maintenance.log (work time, cameras, alerts, reports, floor plan, cleanups) and accounts.log
(passwords). Officers' decisions are in Decision History, not here.
"""
from __future__ import annotations

from .decision_engine import work_time_rule

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
TIMING_NAMES = {"stay_escalate_seconds": ("Escalate a long stay after", "s"),
                "second_snapshot_seconds": ("Second picture after", "s"),
                "reminder_minutes": ("Reminder after", "min")}
RULE_NAMES = {"allowed": "staff allowed", "badge": "badge needed", "watched": "watched"}
DIRECTION_NAMES = {"in": "away from the camera", "out": "towards the camera", "both": "both ways"}


def _hours(z: dict) -> str:
    w = z.get("permitted_hours") or []
    if not w:
        return "never open"
    a, b = w[0]
    return "open all day" if a == "00:00" and b in ("23:59", "00:00") else ", ".join(f"{x}–{y}" for x, y in w)


def _num(v) -> str:
    return f"{v:g}" if isinstance(v, (int, float)) else str(v)


def zone_changes(before: list, after: list) -> list[str]:
    old, new = {z["id"]: z for z in before}, {z["id"]: z for z in after}
    out = []
    for zid, z in new.items():
        kind = "door" if z.get("kind") == "door" else "area"
        if zid not in old:
            out.append(f"Added {kind} “{z['name']}”: {_hours(z)}, "
                       f"{'badge required' if z.get('requires_access_record', True) else 'no badge needed'}")
            continue
        o, name = old[zid], z["name"]
        if o["name"] != name:
            out.append(f"Renamed “{o['name']}” to “{name}”")
        if o.get("kind", "area") != z.get("kind", "area"):
            out.append(f"“{name}”: now {'a door' if kind == 'door' else 'an area'}")
        if _hours(o) != _hours(z):
            out.append(f"“{name}”: allowed hours {_hours(o)} → {_hours(z)}")
        if o.get("requires_access_record", True) != z.get("requires_access_record", True):
            out.append(f"“{name}”: badge {'required' if z.get('requires_access_record', True) else 'no longer required'}")
        if work_time_rule(o) != work_time_rule(z):
            out.append(f"“{name}”: during work time {RULE_NAMES[work_time_rule(o)]} → {RULE_NAMES[work_time_rule(z)]}")
        if o.get("door_direction", "in") != z.get("door_direction", "in") and kind == "door":
            out.append(f"“{name}”: reports passages {DIRECTION_NAMES[o.get('door_direction', 'in')]} → "
                       f"{DIRECTION_NAMES[z.get('door_direction', 'in')]}")
        if o.get("polygon") != z.get("polygon"):
            out.append(f"“{name}”: shape or position changed on the picture")
    out += [f"Deleted {'door' if z.get('kind') == 'door' else 'area'} “{z['name']}”" for zid, z in old.items() if zid not in new]
    return out


def _settings_entry(r: dict) -> list[dict]:
    before, after = r.get("before") or {}, r.get("after") or {}
    entries = []
    base = {"at": r.get("changed_at", ""), "by": r.get("changed_by", "?")}
    if "auto_doors" in after:
        a, b = before.get("auto_doors") or {}, after["auto_doors"]
        names = {"enabled": "switched", "camera_side": "cameras film the doors from", "report": "report",
                 "permitted_hours": "allowed hours", "requires_access_record": "badge needed",
                 "work_time_rule": "during work time", "rescan_minutes": "look for doors every (min)"}
        lines = [f"{names.get(k, k)}: {_fmt(a.get(k))} → {_fmt(b.get(k))}" for k in b if a.get(k) != b.get(k)]
        return [{**base, "area": "Automatic doors", "title": "Automatic doors settings changed",
                 "details": lines or ["saved without changes"]}]
    lines = zone_changes(before.get("zones", []), after.get("zones", []))
    if lines:
        entries.append({**base, "area": "Zones", "title": f"Restricted zones: {len(lines)} change{'s' if len(lines) > 1 else ''}",
                        "details": lines})
    if before.get("retention_days") is not None and "retention_days" in after and before["retention_days"] != after["retention_days"]:
        entries.append({**base, "area": "Data", "title": "Data kept for",
                        "details": [f"{_num(before['retention_days'])} days → {_num(after.get('retention_days'))} days"]})
    timing = [f"{TIMING_NAMES[k][0]}: {_num(before[k])} → {_num(after[k])} {TIMING_NAMES[k][1]}"
              for k in TIMING_NAMES if k in before and k in after and before[k] != after[k]]
    if timing:
        entries.append({**base, "area": "Timings", "title": "Time in zone and reminders", "details": timing})
    if not entries:
        entries.append({**base, "area": "Settings", "title": "Settings saved without changes", "details": []})
    return entries


def _fmt(v) -> str:
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, list):
        return ", ".join(f"{a}–{b}" for a, b in v) if v and isinstance(v[0], list) else ", ".join(map(str, v)) or "none"
    return "—" if v is None else str(v)


def _maintenance_entry(m: dict) -> dict | None:
    t, base = m.get("type"), {"at": m.get("changed_at", ""), "by": m.get("username", "?")}
    cam = m.get("camera", "")
    if t == "work_time_changed":
        s = m.get("schedule")
        details = [f"Work time switched {'ON' if m.get('enabled') else 'OFF'}"]
        if s:
            details.append(f"Work hours {s['start']}–{s['end']}, {' '.join(DAYS[d] for d in s.get('days', []))}")
        return {**base, "area": "Work time", "title": f"Work time {'ON' if m.get('enabled') else 'OFF'}", "details": details}
    simple = {
        "phone_alerts_changed": ("Alerts", "WhatsApp alerts " + ("connected" if m.get("enabled") else "turned off"), []),
        "camera_added": ("Cameras", f"Camera added: {cam}", []),
        "camera_changed": ("Cameras", f"Camera changed: {cam}", m.get("changes") or []),
        "camera_removed": ("Cameras", f"Camera removed: {cam}", []),
        "camera_started": ("Cameras", f"Camera started watching: {cam}", []),
        "camera_stopped": ("Cameras", f"Camera stopped watching: {cam}", []),
        "camera_problem": ("Cameras", f"Camera problem: {cam}", [m.get("message", "")]),
        "detector_started": ("Cameras", "Security camera started", [m.get("source", "")]),
        "detector_stopped": ("Cameras", "Security camera stopped", []),
        "report_schedule_changed": ("Reports", "Daily report " + (f"sent every day at {m.get('time')}" if m.get("enabled") else "no longer sent automatically"), []),
        "daily_report_sent": ("Reports", f"Daily report of {m.get('day', '')} sent on WhatsApp", [f"to {m.get('sent', 0)} phone(s)"]),
        "floor_plan_changed": ("Floor plan", "Floor plan picture changed", []),
        "events_cleared": ("Data", f"Events to review cleared: {m.get('deleted_events', 0)} deleted", []),
    }
    if t not in simple:
        return None
    area, title, details = simple[t]
    return {**base, "area": area, "title": title, "details": [d for d in details if d]}


def _account_entry(a: dict) -> dict | None:
    base = {"at": a.get("changed_at", ""), "by": a.get("username", "?"), "area": "Accounts"}
    t = a.get("type")
    if t == "password_changed":
        return {**base, "title": "Password changed", "details": ["the account's other sessions were logged out"]}
    if t == "profile_changed":
        return {**base, "title": "Profile updated", "details": [f"changed: {', '.join(a.get('fields', []))}"]}
    if t in ("profile_photo_changed", "profile_photo_removed"):
        return {**base, "title": "Profile photo " + ("changed" if t == "profile_photo_changed" else "removed"), "details": []}
    return None


def _fill_timings(settings_log: list[dict], current: dict | None) -> list[dict]:
    """Older records kept the timings before a save but not after it: what came after one save is
    what the next save found (or, for the last one, the current settings)."""
    records = sorted(settings_log, key=lambda r: r.get("changed_at", ""))
    out = []
    for i, r in enumerate(records):
        after = dict(r.get("after") or {})
        later = (records[i + 1].get("before") or {}) if i + 1 < len(records) else (current or {})
        for k in TIMING_NAMES:
            if k in (r.get("before") or {}) and k not in after and k in later:
                after[k] = later[k]
        out.append({**r, "after": after})
    return out


def build(settings_log: list[dict], maintenance_log: list[dict], accounts_log: list[dict],
          current: dict | None = None) -> list[dict]:
    """Every change, newest first: {at, by, area, title, details: [plain-language lines]}.
    `current`: the settings now (config.json), to complete older records."""
    entries = [e for r in _fill_timings(settings_log, current) for e in _settings_entry(r)]
    entries += [e for m in maintenance_log if (e := _maintenance_entry(m))]
    entries += [e for a in accounts_log if (e := _account_entry(a))]
    return sorted(entries, key=lambda e: e["at"], reverse=True)
