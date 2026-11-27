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


def should_report_entry(category: str, ts: datetime, zone: dict,
                        records: AccessRecords, cfg: dict) -> bool:
    """Report only human entries lacking authorization or occurring outside permitted hours."""
    if category != "human":
        return False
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

    # R3 – humans and vehicles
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
