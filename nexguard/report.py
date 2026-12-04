"""Daily report: a one-page summary of a day for shift handover.

Built from the events as the dashboard sees them (with decisions) and the maintenance log
(cameras, work time, cleanups). Shown as a printable page (Save as PDF from the browser's print
dialog) and sent as a WhatsApp message, by hand or every day at a set time.
"""
from __future__ import annotations

import html
import statistics
from collections import Counter
from datetime import date, datetime

RECS = ["Escalate", "Request Confirmation", "Notify", "Ignore"]
CAMERA_KINDS = {"camera_started": "started watching", "camera_stopped": "stopped watching",
                "camera_problem": "problem", "camera_added": "added", "camera_removed": "removed",
                "camera_changed": "changed"}


def _day(iso: str | None) -> str:
    return (iso or "")[:10]


def _minutes(seconds: float) -> str:
    s = round(seconds)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60:02d} s"
    return f"{s // 3600} h {(s % 3600) // 60:02d} min"


def build(day: date, events: list[dict], maintenance: list[dict]) -> dict:
    d = day.isoformat()
    todays = sorted((e for e in events if _day(e["timestamp"]) == d), key=lambda e: e["timestamp"])
    people = [e for e in todays if e["category"] == "human"]
    resolved = [e for e in people if e["status"] == "resolved"]
    waits = []
    for e in resolved:
        try:
            waits.append((datetime.fromisoformat(e["decidedAt"]) - datetime.fromisoformat(e.get("recordedAt") or e["timestamp"])).total_seconds())
        except (TypeError, ValueError):
            pass
    hours = Counter(int(e["timestamp"][11:13]) for e in people if len(e["timestamp"]) >= 13)
    busiest = hours.most_common(1)[0] if hours else None
    overrides = [e for e in resolved if e.get("finalDecision") and e["finalDecision"] != e["recommendation"]]
    escalations = [e for e in people if e["recommendation"] == "Escalate" or e.get("finalDecision") == "Escalate"]
    log = sorted((m for m in maintenance if _day(m.get("changed_at")) == d), key=lambda m: m.get("changed_at", ""))
    return {
        "day": d,
        "total": len(people),
        "by_recommendation": {r: sum(e["recommendation"] == r for e in people) for r in RECS},
        "resolved": len(resolved),
        "waiting": sum(e["status"] != "resolved" for e in people),
        "overrides": len(overrides),
        "agreement": round(100 * (len(resolved) - len(overrides)) / len(resolved)) if resolved else None,
        "median_response": _minutes(statistics.median(waits)) if waits else None,
        "by_zone": Counter(e["zoneName"] for e in people).most_common(),
        "by_camera": Counter(e.get("camera") or "Camera" for e in people).most_common(),
        "by_reviewer": Counter(e.get("reviewer") or "?" for e in resolved).most_common(),
        "busiest_hour": f"{busiest[0]:02d}:00–{(busiest[0] + 1) % 24:02d}:00 ({busiest[1]} events)" if busiest else None,
        "escalations": [{"time": e["timestamp"][11:16], "zone": e["zoneName"], "camera": e.get("camera") or "",
                         "decision": e.get("finalDecision") or "waiting", "reviewer": e.get("reviewer") or "",
                         "id": e["id"]} for e in escalations],
        "cameras": [{"time": m["changed_at"][11:16], "camera": m.get("camera", ""), "what": CAMERA_KINDS[m["type"]],
                     "by": m.get("username", ""), "message": m.get("message", "")}
                    for m in log if m.get("type") in CAMERA_KINDS],
        "work_time": [{"time": m["changed_at"][11:16], "by": m.get("username", ""), "on": bool(m.get("enabled"))}
                      for m in log if m.get("type") == "work_time_changed"],
    }


def text(r: dict) -> str:
    """The report as a WhatsApp message."""
    when = datetime.fromisoformat(r["day"]).strftime("%d/%m/%Y")
    lines = [f"📄 *NexGuard daily report · {when}*", ""]
    if not r["total"]:
        lines.append("No one entered a restricted zone.")
    else:
        b = r["by_recommendation"]
        lines += [f"*{r['total']} entries* · 🚨 {b['Escalate']} Escalate · ❓ {b['Request Confirmation']} to confirm · 🔔 {b['Notify']} Notify",
                  f"Decided: {r['resolved']} · still waiting: {r['waiting']}"
                  + (f" · median response {r['median_response']}" if r["median_response"] else ""),
                  f"Officers agreed with the AI: {r['agreement']}%" if r["agreement"] is not None else "",
                  f"Busiest hour: {r['busiest_hour']}" if r["busiest_hour"] else "",
                  "Zones: " + ", ".join(f"{z} {n}" for z, n in r["by_zone"])]
        if r["escalations"]:
            lines += ["", "*Escalations*"] + [f"• {x['time']} {x['zone']}{' · ' + x['camera'] if x['camera'] else ''} → {x['decision']}"
                                              for x in r["escalations"][:10]]
    problems = [c for c in r["cameras"] if c["what"] == "problem"]
    if problems:
        lines += ["", "*Camera problems*"] + [f"• {c['time']} {c['camera']}: {c['message']}" for c in problems[:10]]
    return "\n".join(x for x in lines if x is not None).replace("\n\n\n", "\n\n").strip()


def page(r: dict) -> str:
    """The report as a printable page (A4)."""
    e = html.escape
    when = datetime.fromisoformat(r["day"]).strftime("%A %d/%m/%Y")
    b = r["by_recommendation"]
    tiles = [("Entries", r["total"]), ("Escalate", b["Escalate"]), ("To confirm", b["Request Confirmation"]),
             ("Notify", b["Notify"]), ("Decided", r["resolved"]), ("Still waiting", r["waiting"]),
             ("Median response", r["median_response"] or "–"), ("Agreed with the AI", f"{r['agreement']}%" if r["agreement"] is not None else "–")]

    def table(title, head, rows, empty):
        if not rows:
            return f"<div><h2>{e(title)}</h2><p class=muted>{e(empty)}</p></div>"
        return (f"<div><h2>{e(title)}</h2><table><thead><tr>{''.join(f'<th>{e(h)}</th>' for h in head)}</tr></thead><tbody>"
                + "".join("<tr>" + "".join(f"<td>{e(str(c))}</td>" for c in row) + "</tr>" for row in rows) + "</tbody></table></div>")

    body = "".join([
        "<div class=tiles>" + "".join(f"<div class=tile><div class=v>{e(str(v))}</div><div class=k>{e(k)}</div></div>" for k, v in tiles) + "</div>",
        f"<p>Busiest hour: <b>{e(r['busiest_hour'])}</b></p>" if r["busiest_hour"] else "",
        "<div class=cols>",
        table("By zone", ["Zone", "Entries"], r["by_zone"], "No entries."),
        table("By camera", ["Camera", "Entries"], r["by_camera"], "No entries."),
        table("Decisions by officer", ["Officer", "Decided"], r["by_reviewer"], "No decisions."),
        "</div>",
        table("Escalations", ["Time", "Zone", "Camera", "Final decision", "Officer"],
              [(x["time"], x["zone"], x["camera"], x["decision"], x["reviewer"]) for x in r["escalations"]], "No escalations."),
        table("Cameras", ["Time", "Camera", "What", "By / details"],
              [(c["time"], c["camera"], c["what"], c["message"] or c["by"]) for c in r["cameras"]], "No camera changes or problems."),
        table("Work time", ["Time", "Switched", "By"], [(w["time"], "ON" if w["on"] else "OFF", w["by"]) for w in r["work_time"]],
              "Not switched this day."),
    ])
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>NexGuard daily report {e(r['day'])}</title><style>
@page {{ size: A4; margin: 14mm }}
body {{ font: 13px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #101828; margin: 0; background: #F4F6FA }}
.sheet {{ max-width: 820px; margin: 24px auto; background: white; padding: 32px 36px; border-radius: 14px; box-shadow: 0 8px 24px rgba(16,24,40,.08) }}
header {{ display: flex; align-items: center; gap: 12px; border-bottom: 3px solid #102A52; padding-bottom: 12px; margin-bottom: 18px }}
header .logo {{ font-weight: 800; font-size: 20px; color: #102A52 }} header .day {{ margin-left: auto; color: #475467; font-weight: 600 }}
h1 {{ font-size: 18px; margin: 0 }} h2 {{ font-size: 14px; margin: 20px 0 8px; color: #102A52 }}
.tiles {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px }}
.tile {{ border: 1px solid #EAECF0; border-radius: 10px; padding: 10px 12px }} .tile .v {{ font-size: 20px; font-weight: 800 }} .tile .k {{ color: #667085; font-size: 12px }}
.cols {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; align-items: start }} td {{ overflow-wrap: anywhere }}
table {{ width: 100%; border-collapse: collapse }} th {{ text-align: left; font-size: 11px; text-transform: uppercase; letter-spacing: .04em; color: #667085; border-bottom: 1px solid #EAECF0; padding: 6px 4px }}
td {{ border-bottom: 1px solid #F2F4F7; padding: 6px 4px }} .muted {{ color: #667085 }}
.bar {{ text-align: right; max-width: 820px; margin: 16px auto 0 }} .bar button {{ font: inherit; font-weight: 700; padding: 10px 18px; border-radius: 10px; border: none; background: #1570EF; color: white; cursor: pointer }}
footer {{ margin-top: 24px; color: #98A2B3; font-size: 11px; text-align: center }}
@media print {{ body {{ background: white }} .sheet {{ box-shadow: none; margin: 0; padding: 0 }} .bar {{ display: none }} }}
</style></head><body>
<div class=bar><button onclick="window.print()">🖨 Print / Save as PDF</button></div>
<div class=sheet><header><span class=logo>🛡️ NexGuard</span><h1>Daily report</h1><span class=day>{e(when)}</span></header>
{body}
<footer>NexGuard · generated {datetime.now():%d/%m/%Y %H:%M} · confidential: for security staff only</footer></div></body></html>"""
