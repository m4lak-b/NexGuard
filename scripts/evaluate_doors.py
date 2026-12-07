"""How well are doors found? Run the door finder on your own pictures and count its mistakes.

1. Put camera pictures in a folder. Name them by what they show:
     door_*.jpg    the picture shows at least one door people walk through
     nodoor_*.jpg  no door (a window, curtains, blinds, a wardrobe, a whiteboard…)
2. Run:   python scripts/evaluate_doors.py my_pictures/  [--sheet result.jpg]

It prints, for each picture, the doors found, and the totals: pictures with doors where a door was
found, and pictures without doors where something was wrongly taken for a door. --sheet saves the
pictures with the doors drawn, to check them by eye. Pictures of your own rooms are the best test.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from nexguard.doors import DoorFinder  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder")
    ap.add_argument("--sheet", help="save the pictures with the doors drawn (a JPEG)")
    a = ap.parse_args()
    pictures = sorted(p for p in Path(a.folder).iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"))
    if not pictures:
        raise SystemExit(f"No pictures in {a.folder}")
    finder, tiles = DoorFinder(), []
    found_in_door, door_pics, wrong_in_nodoor, nodoor_pics = 0, 0, 0, 0
    for p in pictures:
        img = cv2.imread(str(p))
        if img is None:
            continue
        doors = finder.find(img)
        is_door = p.name.lower().startswith("door")
        if is_door:
            door_pics += 1
            found_in_door += bool(doors)
        else:
            nodoor_pics += 1
            wrong_in_nodoor += bool(doors)
        verdict = ("ok" if doors else "MISSED") if is_door else ("ok" if not doors else "WRONG: not a door")
        print(f"{p.name:32} {len(doors)} door(s) {verdict}")
        if a.sheet:
            h, w = img.shape[:2]
            for d in doors:
                x1, y1, x2, y2 = (int(v * s) for v, s in zip(d["box"], (w, h, w, h)))
                cv2.rectangle(img, (x1, y1), (x2, y2), (0, 0, 255), max(3, w // 200))
            t = cv2.resize(img, (400, int(400 * h / w)))[:300]
            t = cv2.copyMakeBorder(t, 0, 330 - t.shape[0], 0, 0, cv2.BORDER_CONSTANT, value=(255, 255, 255))
            cv2.putText(t, p.name[:40], (5, 322), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)
            tiles.append(t)
    print()
    if door_pics:
        print(f"Pictures with doors : a door found in {found_in_door}/{door_pics}")
    if nodoor_pics:
        print(f"Pictures without    : something taken for a door in {wrong_in_nodoor}/{nodoor_pics}")
    if a.sheet and tiles:
        while len(tiles) % 4:
            tiles.append(np.full_like(tiles[0], 255))
        cv2.imwrite(a.sheet, np.vstack([np.hstack(tiles[i:i + 4]) for i in range(0, len(tiles), 4)]))
        print(f"Sheet saved: {a.sheet}")


if __name__ == "__main__":
    main()
