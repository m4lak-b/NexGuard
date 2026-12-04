"""Measure the agent against labelled test cases (SRD NFR1, NFR3, NFR4).

    python scripts/evaluate_agent.py                         # uses tests/fixtures/labelled_cases.csv
    python scripts/evaluate_agent.py my_cases.csv            # your own labelled cases

CSV columns: case_id, description, category, detected_class, timestamp, mean_confidence,
partially_visible (yes/no), appeared_inside (yes/no), access_records (JSON list or
"unavailable"), expected (one of the 4 responses), uncertain_case (yes/no).

NFR2 (boundary-crossing accuracy) needs labelled VIDEO: run the detector on each clip and
compare the number of entry events with the number of real crossings you counted.
"""
import csv
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from nexguard.decision_engine import AccessRecords, EntryEvent, recommend  # noqa: E402

CFG = json.loads((ROOT / "config" / "config.json").read_text(encoding="utf-8"))
# This labelled dataset uses server-room records and a fixed 08:00–18:00 schedule.
# Keep its evaluation context stable when an administrator edits their live camera zones.
ZONE = {"id": "server-room", "name": "Server Room", "permitted_hours": [["08:00", "18:00"]],
        "requires_access_record": True, "animal_response": "Notify"}
CFG.update(uncertain_confidence=0.55, badge_window_seconds=30)
path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "tests" / "fixtures" / "labelled_cases.csv"
yes = lambda v: v.strip().lower() in ("yes", "true", "1")  # noqa: E731

rows, times = [], []
for c in csv.DictReader(open(path, encoding="utf-8")):
    ev = EntryEvent(c["case_id"], ZONE["id"], ZONE["name"], 0, c["category"], c["detected_class"],
                    c["timestamp"], float(c["mean_confidence"]), yes(c["partially_visible"]),
                    yes(c["appeared_inside"]))
    recs = None if c["access_records"].strip() == "unavailable" else json.loads(c["access_records"])
    t0 = time.perf_counter()
    got, reason, _ = recommend(ev, ZONE, AccessRecords(recs), CFG)
    times.append((time.perf_counter() - t0) * 1000)
    rows.append((c, got, reason))

print(f"{'Case':5} {'Expected':22} {'Got':22} OK  Description")
for c, got, _ in rows:
    ok = "✓" if got == c["expected"] else "✗"
    print(f"{c['case_id']:5} {c['expected']:22} {got:22} {ok}   {c['description']}")

n = len(rows)
if not n:
    raise SystemExit("No labelled cases found")
correct = sum(got == c["expected"] for c, got, _ in rows)
unc = [(c, got) for c, got, _ in rows if yes(c["uncertain_case"])]
unc_ok = sum(got == "Request Confirmation" for _, got in unc)
times.sort()
p95 = times[max(0, int(round(0.95 * n)) - 1)]
print("\nResults")
print(f"  NFR3 recommendation accuracy : {correct}/{n} = {correct / n:.0%}  (target ≥ 90%)")
print(f"  NFR4 safe uncertainty        : {unc_ok}/{len(unc)} = {unc_ok / max(1, len(unc)):.0%}  (target ≥ 95%)")
print(f"  NFR1 decision time (p95)     : {p95:.3f} ms for the rules; add ~{CFG['confirm_frames']} frames "
      f"of video to confirm a crossing (target ≤ 5 s)")

# Fail CI when a supplied dataset does not meet the documented regression targets.
if correct / n < 0.90 or (unc and unc_ok / len(unc) < 0.95):
    raise SystemExit(1)
