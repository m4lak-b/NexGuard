"""NexGuard decision engine – pure logic, no camera or AI libraries needed.

Given one restricted-area entry event, the zone rules and the access-control
records, it recommends EXACTLY ONE response (SRD FR5):

    Ignore | Notify | Request Confirmation | Escalate

Rules are checked in a fixed order (see README "What NexGuard reports"):
uncertainty first, so the agent never guesses (FR6 / NFR4), and every
explanation only uses facts that were supplied (no identity, no faces – FR4).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta

RESPONSES = ("Ignore", "Notify", "Request Confirmation", "Escalate")

HUMAN = {"person"}
ANIMAL = {"bird", "cat", "dog", "horse", "sheep", "cow",
          "elephant", "bear", "zebra", "giraffe"}
VEHICLE = {"bicycle", "car", "motorcycle", "bus", "train", "truck", "boat"}


def category_of(class_name: str) -> str | None:
    """Map a COCO class name to a NexGuard category (or None = ignore)."""
    if class_name in HUMAN:
        return "human"
    if class_name in ANIMAL:
        return "animal"
    if class_name in VEHICLE:
        return "vehicle"
    return None


@dataclass
class EntryEvent:
    event_id: str
    zone_id: str
    zone_name: str
    track_id: int
    category: str
    detected_class: str
    timestamp: str                 # camera clock, ISO format
    mean_confidence: float
    partially_visible: bool
    appeared_inside: bool
    recommendation: str = ""
    reason: str = ""
    evidence: list = field(default_factory=list)
    snapshot: str = ""             # file name of the encrypted evidence image
    recorded_at: str = ""          # real time the event was written (retention)
    latency_ms: float = 0.0        # crossing confirmed -> recommendation (NFR1)
    camera: str = ""               # name of the camera that saw it (Cameras page)
    direction: str = ""            # doors: "in" (going in) or "out" (coming out)


def _parse_hhmm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


def within_permitted_hours(ts: datetime, windows: list) -> bool:
    t = ts.time()
    for start_s, end_s in windows:
        start, end = _parse_hhmm(start_s), _parse_hhmm(end_s)
        if start <= end:
            if start <= t <= end:
                return True
        elif t >= start or t <= end:   # window that crosses midnight
            return True
    return False


def access_rule_text(zone: dict) -> str:
    hours = ", ".join(f"{a}–{b}" for a, b in zone.get("permitted_hours", []))
    rec = ("valid access record required" if zone.get("requires_access_record", True)
           else "no access record required")
    return f"Permitted {hours or 'never'} · {rec}"


class AccessRecords:
    """Access-control log (badge swipes at the zone's door).

    A 'granted' swipe authorizes ONE entry within `window_s` seconds,
    so two people entering on one badge (tailgating) are caught.
    `records=None` means the access system is unavailable.
    """

    def __init__(self, records: list | None):
        self.available = records is not None
        self.records = [{**r, "_t": datetime.fromisoformat(r["time"]), "_used": False}
                        for r in (records or [])]

    def match(self, zone_id: str, ts: datetime, window_s: int):
        lo, hi = ts - timedelta(seconds=window_s), ts + timedelta(seconds=5)
        near = [r for r in self.records if r["zone"] == zone_id and lo <= r["_t"] <= hi]
        granted = [r for r in near if r["result"] == "granted" and not r["_used"]
                   and ("valid_until" not in r
                        or ts <= datetime.fromisoformat(r["valid_until"]))]
        denied = [r for r in near if r["result"] == "denied"]
        return granted, denied


DEFAULT_WORK_TIME = {"enabled": False, "start": "08:00", "end": "18:00", "days": [0, 1, 2, 3, 4, 5, 6]}


def work_time_settings(cfg: dict) -> dict:
    """👷 Work time: {enabled, start, end, days (0 = Monday)}. Configs from before the schedule
    only had `work_time_mode` (on/off): it becomes the switch, with the default schedule."""
    wt = cfg.get("work_time")
    if isinstance(wt, dict):
        return {**DEFAULT_WORK_TIME, **{k: wt[k] for k in DEFAULT_WORK_TIME if k in wt}}
    return {**DEFAULT_WORK_TIME, "enabled": bool(cfg.get("work_time_mode", False))}


def work_time_active(ts: datetime, cfg: dict) -> bool:
    """True when work time is switched on AND `ts` is inside its schedule (start-end on one of
    its days; an end before the start runs past midnight; start = end means all day)."""
    w = work_time_settings(cfg)
    if not w["enabled"]:
        return False
    start, end, t = _parse_hhmm(w["start"]), _parse_hhmm(w["end"]), ts.time()
    if start == end:
        return ts.weekday() in w["days"]
    if start < end:
        return ts.weekday() in w["days"] and start <= t < end
    if t >= start:                                   # overnight: evening part belongs to today
        return ts.weekday() in w["days"]
    return t < end and (ts.weekday() - 1) % 7 in w["days"]   # after midnight: the shift began yesterday


WORK_TIME_RULES = ("allowed", "badge", "watched")


def work_time_rule(zone: dict) -> str:
    """What a zone does during 👷 work time: "allowed" (staff may be here: no alerts), "badge"
    (a valid badge swipe is needed: people without one are reported) or "watched" (the zone's
    usual hours and badge rule apply). Older configs only had `work_time_allowed` (on/off)."""
    rule = zone.get("work_time_rule")
    if rule in WORK_TIME_RULES:
        return rule
    return "allowed" if zone.get("work_time_allowed", True) else "watched"


def should_report_entry(category: str, ts: datetime, zone: dict,
                        records: AccessRecords, cfg: dict) -> bool:
    """Report only human entries lacking authorization or occurring outside permitted hours.

    Work time (`cfg["work_time"]`, the dashboard's 👷 button and schedule): while it is switched on
    and the time is inside its work hours, each zone follows its work-time rule (`work_time_rule`):
    "allowed" – staff are at work, nobody is reported, whatever the zone's own permitted hours;
    "badge"   – people with a valid badge swipe are not reported, everyone else is;
    "watched" – the zone's usual permitted hours and badge rule apply (e.g. a door no one may use)."""
    if category != "human":
        return False
    if work_time_active(ts, cfg):
        rule = work_time_rule(zone)
        if rule == "allowed":
            return False
        if rule == "badge":
            if not records.available:
                return True
            granted, denied = records.match(zone["id"], ts, cfg["badge_window_seconds"])
            if granted and not denied:
                granted[0]["_used"] = True
                return False
            return True
    if not within_permitted_hours(ts, zone.get("permitted_hours", [])):
        return True
    if not zone.get("requires_access_record", True):
        return False
    if not records.available:
        return True
    granted, denied = records.match(zone["id"], ts, cfg["badge_window_seconds"])
    if granted and not denied:
        granted[0]["_used"] = True
        return False
    return True


def recommend(event: EntryEvent, zone: dict, records: AccessRecords,
              cfg: dict) -> tuple[str, str, list]:
    """Return (recommendation, reason, evidence list)."""
    ts = datetime.fromisoformat(event.timestamp)
    in_hours = within_permitted_hours(ts, zone.get("permitted_hours", []))
    evidence = [f"{event.category} ({event.detected_class}) crossed into "
                f"'{zone['name']}' at {ts:%H:%M:%S}",
                f"Detection confidence {event.mean_confidence:.0%}",
                "Inside permitted hours" if in_hours else "Outside permitted hours"]

    # R1 – insufficient visual evidence -> a human must check
    problems = []
    if event.mean_confidence < cfg["uncertain_confidence"]:
        problems.append("low detection confidence")
    if event.partially_visible:
        problems.append("object only partly visible")
    if event.appeared_inside:
        problems.append("object first seen already inside the zone")
    if problems and event.category != "animal":
        return ("Request Confirmation", "Evidence is insufficient (" + ", ".join(problems)
                + "); a security officer should verify.", evidence)

    # R2 – animals are not an authorization question
    if event.category == "animal":
        return (zone.get("animal_response", "Notify"),
                f"An animal ({event.detected_class}) entered the zone; "
                "no access authorization applies.", evidence)

    # R3 – work time in a zone where a badge is needed: no valid swipe = possible intruder
    if work_time_active(ts, cfg) and work_time_rule(zone) == "badge":
        evidence[2] = "Work time: a valid badge is needed in this zone"
        if not records.available:
            return ("Request Confirmation", "Work time: a badge is needed in this zone, but the access-control "
                    "records are not available, so the badge cannot be checked.", evidence)
        granted, denied = records.match(zone["id"], ts, cfg["badge_window_seconds"])
        if granted and denied:
            evidence.append("Both granted and denied badge swipes found")
            return ("Request Confirmation", "Access records are contradictory "
                    "(granted and denied swipes at the same time).", evidence)
        if denied:
            evidence.append("Access DENIED at the door")
            return ("Escalate", "Entry during work time after the access system denied a badge "
                                "at this zone.", evidence)
        if granted:
            granted[0]["_used"] = True
            evidence.append(f"Valid access record {granted[0].get('badge', '')} at {granted[0]['_t']:%H:%M:%S}")
            return ("Ignore", "Work time: a valid access record matches this entry.", evidence)
        evidence.append("No matching access record")
        return ("Escalate", "Work time: no valid badge swipe for this entry. Possible intruder "
                            "(or someone who followed a colleague in without swiping).", evidence)

    # R4 – humans and vehicles
    if not zone.get("requires_access_record", True):
        if in_hours:
            return ("Ignore", "Entry during permitted hours; this zone does not "
                              "require an access record.", evidence)
        return ("Escalate", "Entry outside permitted hours in a zone that is "
                            "closed at this time.", evidence)

    if not records.available:
        return ("Request Confirmation", "Access-control records are not available, "
                "so authorization cannot be checked.", evidence)

    granted, denied = records.match(zone["id"], ts, cfg["badge_window_seconds"])
    if granted and denied:
        evidence.append("Both granted and denied badge swipes found")
        return ("Request Confirmation", "Access records are contradictory "
                "(granted and denied swipes at the same time).", evidence)
    if denied:
        evidence.append("Access DENIED at the door")
        return ("Escalate", "Entry happened after the access system denied a "
                            "badge at this zone.", evidence)
    if granted:
        rec = granted[0]
        rec["_used"] = True                      # one swipe = one entry
        evidence.append(f"Valid access record {rec.get('badge', '')} at {rec['_t']:%H:%M:%S}")
        if not in_hours:
            return ("Notify", "A valid access record matches this entry, but it occurred "
                    "outside permitted hours; a security officer should review.", evidence)
        return ("Ignore", "A valid access record matches this entry.", evidence)

    evidence.append("No matching access record")
    if in_hours:
        return ("Notify", "Entry during permitted hours but with no matching "
                          "access record (possible tailgating).", evidence)
    return ("Escalate", "Entry outside permitted hours with no valid authorization.",
            evidence)


def format_stay(seconds: float) -> str:
    """42 s, 1 min 05 s, 1 h 02 min"""
    s = int(round(seconds))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60:02d} s"
    return f"{s // 3600} h {s % 3600 // 60:02d} min"


def escalate_long_stay(recommendation: str, reason: str, evidence: list, category: str,
                       stay_seconds: float | None, limit_seconds: float) -> tuple[str, str, list]:
    """A person who stays in a restricted zone longer than `limit_seconds` (config
    `stay_escalate_seconds`, 0 = off) is escalated: walking through by mistake and staying
    inside are different situations. Only raises the response, never lowers it."""
    if (category != "human" or not limit_seconds or stay_seconds is None
            or stay_seconds < limit_seconds or recommendation == "Escalate"):
        return recommendation, reason, evidence
    fact = (f"Stayed in the zone for {format_stay(stay_seconds)}, longer than the "
            f"{format_stay(limit_seconds)} limit.")
    return ("Escalate", f"{fact} Recommended at first: {recommendation}. {reason}",
            [*evidence, f"time in zone: {format_stay(stay_seconds)} (limit {format_stay(limit_seconds)})"])
