"""Take test pictures with a camera, for scripts/evaluate_doors.py.

Point the camera (this computer's, an iPhone through Continuity Camera, or a network camera) at a
door, run this, and move the camera a little between pictures: different angles, distances and
light. Then do the same in front of things that are NOT doors (windows, curtains, wardrobes,
whiteboards) with --label nodoor.

  python scripts/collect_pictures.py --label door                 # 10 pictures, one every 3 s
  python scripts/collect_pictures.py --label nodoor --count 15
  python scripts/collect_pictures.py --source 1 --label door      # another camera (1 = often the iPhone)
  python scripts/evaluate_doors.py test_pictures/ --sheet result.jpg

The pictures go to test_pictures/ (never published: it is in .gitignore, it shows your rooms).
"""
from __future__ import annotations

import argparse
import time
from datetime import datetime
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--label", choices=["door", "nodoor"], required=True, help="what the pictures show")
    ap.add_argument("--source", default="0", help="0 = this computer's camera, 1, 2… other cameras, or a camera address")
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--every", type=float, default=3.0, help="seconds between pictures (time to move the camera)")
    ap.add_argument("--out", default=str(ROOT / "test_pictures"))
    a = ap.parse_args()

    cap = cv2.VideoCapture(int(a.source) if a.source.isdigit() else a.source)
    if not cap.isOpened():
        raise SystemExit(f"Camera {a.source} could not be opened. On a Mac, allow the Terminal to use the camera "
                         "(System Settings → Privacy & Security → Camera), or try --source 1.")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    print(f"Taking {a.count} '{a.label}' pictures, one every {a.every:g} s. Move the camera a little between them.")
    for _ in range(5):                                 # let the camera adjust its exposure
        cap.read()
    taken = 0
    try:
        while taken < a.count:
            ok, frame = cap.read()
            if not ok:
                raise SystemExit("The camera stopped sending pictures.")
            name = out / f"{a.label}_{datetime.now():%Y%m%d_%H%M%S}_{taken + 1:02d}.jpg"
            cv2.imwrite(str(name), frame)
            taken += 1
            print(f"  {taken}/{a.count}  {name.name}")
            if taken < a.count:
                time.sleep(a.every)
    finally:
        cap.release()
    print(f"Done. Check the pictures in {out}/ (delete the bad ones), then run:\n"
          f"  python scripts/evaluate_doors.py {out}/ --sheet result.jpg")


if __name__ == "__main__":
    main()
