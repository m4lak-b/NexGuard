"""Measure boundary-crossing accuracy on labelled video clips (SRD NFR2: ≥ 95%).

1. Record short clips at your restricted zone (or use public footage you may use).
2. Watch each clip and COUNT by hand how many people enter the zone.
3. Write them in a CSV (example: tests/fixtures/crossing_labels_example.csv):

       clip,expected_human,zone,notes
       clips/gate_01.mp4,2,server-room,two people enter during monitoring

   `zone` is the id of the zone you counted entries for (empty = all zones in the config). Without
   it, adding another zone to the config would change the score.

4. Run:   python scripts/evaluate_crossings.py my_labels.csv  [--imgsz 960] [--model yolo11s.pt]

For people:    correct = min(detected, expected)
               missed  = expected − correct          (false negatives)
               extra   = detected − correct          (false positives)
Accuracy = correct / (correct + missed + extra)       — a count-based score: it penalises both
misses and false alarms, but it cannot tell WHICH object crossed (check snapshots for that).
"""
import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from nexguard.decision_engine import AccessRecords  # noqa: E402
from nexguard.detector import Pipeline, YoloTracker  # noqa: E402
from nexguard.secure_store import SETTINGS_DIR, ensure_config  # noqa: E402
from nexguard.sources import FileFrameReader, Source  # noqa: E402

CATS = ("human",)


def count_entries(clip: Path, cfg: dict, model: str, imgsz: int) -> dict:
    reader = FileFrameReader(Source(str(clip), live=False))
    detect = YoloTracker(model, cfg["detection_confidence"], imgsz)      # fresh tracker per clip
    pipe = Pipeline(cfg, AccessRecords([]))
    found, i = {c: 0 for c in CATS}, 0
    while True:
        ok, frame = reader.read()
        if not ok:
            break
        events, _ = pipe.process(frame, datetime(2026, 1, 1, 12), i / reader.fps, detect(frame))
        for e in events:
            found[e.category] += 1
        i += 1
    reader.release()
    return found


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("labels", help="CSV with clip,expected_human,notes")
    ap.add_argument("--config", default=str(SETTINGS_DIR / "config.json"))
    ap.add_argument("--model")
    ap.add_argument("--imgsz", type=int)
    a = ap.parse_args()
    cfg = json.loads(ensure_config(a.config).read_text(encoding="utf-8"))
    model, imgsz = a.model or cfg.get("model", "yolo11n.pt"), a.imgsz or cfg.get("imgsz", 640)
    base = Path(a.labels).resolve().parent

    tot = {"correct": 0, "missed": 0, "extra": 0}
    print(f"{'Clip':32} {'expected people':17} {'detected people':17} result")
    for row in csv.DictReader(open(a.labels, encoding="utf-8")):
        clip = Path(row["clip"]) if Path(row["clip"]).is_absolute() else base / row["clip"]
        exp = {c: int(row[f"expected_{c}"]) for c in CATS}
        zone_id = (row.get("zone") or "").strip()
        clip_cfg = cfg
        if zone_id:
            clip_cfg = {**cfg, "zones": [z for z in cfg["zones"] if z["id"] == zone_id]}
            if not clip_cfg["zones"]:
                raise SystemExit(f"{clip.name}: zone '{zone_id}' is not in {a.config}")
        got = count_entries(clip, clip_cfg, model, imgsz)
        ok_all = True
        for c in CATS:
            corr = min(exp[c], got[c])
            tot["correct"] += corr
            tot["missed"] += exp[c] - corr
            tot["extra"] += got[c] - corr
            ok_all &= exp[c] == got[c]
        e = str(exp["human"])
        g = str(got["human"])
        print(f"{clip.name[:32]:32} {e:17} {g:17} {'✓' if ok_all else '✗'}")
    denom = sum(tot.values()) or 1
    acc = tot["correct"] / denom
    print(f"\nNFR2 boundary-crossing accuracy: {tot['correct']}/{denom} = {acc:.0%} "
          f"(missed {tot['missed']}, false alarms {tot['extra']})  target ≥ 95%  "
          f"{'PASS' if acc >= 0.95 else 'NOT YET'}")


if __name__ == "__main__":
    main()
