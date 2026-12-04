/**
 * Browser detection logic (no React, no DOM): tracking people across pictures, deciding when a
 * person is in a zone, and pacing the analysis of a live camera. Used by CameraMonitor.tsx and
 * tested by tests/browserDetection.test.ts.
 */

/** Raw detection: bbox = [x, y, width, height] in video pixels, class = COCO class name */
export interface Detection { bbox: [number, number, number, number]; class: string; score: number }

export interface BrowserConfig {
  detectionConfidence: number;   // a new person needs this score; weaker boxes only keep a known person
  confirmFrames: number;         // in the zone for this many analysed pictures…
  confirmSeconds: number;        // …or for 2 pictures at least this far apart (0 = off: always confirmFrames)
  reentrySeconds: number;        // must be outside this long before a new entry counts
  cooldownSeconds: number;       // the same person in the same zone alerts at most once in this time
  zoneOverlap: number;           // share of the box inside the zone that counts as "in" (0 = feet only)
}
// same values as config/config.json (detection_confidence, confirm_frames, …, alert_cooldown_seconds)
export const BROWSER_CONFIG: BrowserConfig = {
  detectionConfidence: 0.35, confirmFrames: 3, confirmSeconds: 0, reentrySeconds: 2,
  cooldownSeconds: 300, zoneOverlap: 0.2,
};

export interface Track {
  id: number; box: [number, number, number, number]; votes: Record<string, number>; confs: number[];
  missed: number; sightings: number;
  insideStreak: number; insideSince: number; outsideSeen: boolean; reported: boolean; reportedAt: number;
  partial: boolean; outsideSince: number | null;
  vx: number; vy: number;                              // movement per analysed picture (pixels)
}

export function iou(a: number[], b: number[]) {
  const x1 = Math.max(a[0], b[0]), y1 = Math.max(a[1], b[1]), x2 = Math.min(a[2], b[2]), y2 = Math.min(a[3], b[3]);
  const inter = Math.max(0, x2 - x1) * Math.max(0, y2 - y1);
  const ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter;
  return ua > 0 ? inter / ua : 0;
}
export const stableClass = (t: Track) => Object.entries(t.votes).sort((a, b) => b[1] - a[1])[0]?.[0] ?? "person";
/** Bottom-centre of the box = where the feet touch the ground. */
export const anchorOf = (b: number[]) => [(b[0] + b[2]) / 2, b[3]] as const;

/** What the AI found: a person, or something non-human (animal, vehicle, other object). */
export type Kind = "human" | "animal" | "vehicle" | "object";
const ANIMALS = new Set(["bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe"]);
const VEHICLES = new Set(["bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat"]);
export const kindOf = (cls: string): Kind =>
  cls === "person" ? "human" : ANIMALS.has(cls) ? "animal" : VEHICLES.has(cls) ? "vehicle" : "object";
/** Lowest score to show something new. People: weaker boxes (down to the model's 0.2) still keep a
 *  person already followed. Other objects need more: the model often sees "skis" or "chair" in noise. */
export const MIN_SCORE: Record<Kind, number> = { human: 0.35, animal: 0.4, vehicle: 0.4, object: 0.5 };

/** Drops "person" boxes that are really a phone held up to the camera (the phone is kept). */
export function suppressPhonePersonFalsePositives(detections: Detection[]): Detection[] {
  const phones = detections.filter(d => d.class === "cell phone");
  return detections.filter(d => {
    if (d.class !== "person") return true;
    const [x1, y1, width, height] = d.bbox, person = [x1, y1, x1 + width, y1 + height];
    const personArea = Math.max(0, width) * Math.max(0, height);
    if (!personArea) return true;
    return !phones.some(phone => {
      if (phone.score < d.score * 0.8) return false;
      const [px, py, pw, ph] = phone.bbox, phoneBox = [px, py, px + pw, py + ph];
      const phoneArea = Math.max(0, pw) * Math.max(0, ph);
      const overlap = Math.max(0, Math.min(person[2], phoneBox[2]) - Math.max(person[0], phoneBox[0])) *
        Math.max(0, Math.min(person[3], phoneBox[3]) - Math.max(person[1], phoneBox[1]));
      return phoneArea >= personArea * 0.8 && overlap >= personArea * 0.8;
    });
  });
}

/** Keeps the same ID for a person across pictures: boxes match by overlap with where the person
 *  is expected to be, or, when few pictures are analysed per second, by a nearby box of similar
 *  size. A person lost for a moment who reappears at the same spot keeps their ID, so they are
 *  not reported twice. */
export class Tracker {
  tracks: Track[] = []; nextId = 1;
  private lost: Track[] = [];
  constructor(private maxMissed = 30, private minIou = 0.25, private keepLost = 60) {}
  private predicted(t: Track): [number, number, number, number] {
    const k = t.missed + 1;
    return [t.box[0] + t.vx * k, t.box[1] + t.vy * k, t.box[2] + t.vx * k, t.box[3] + t.vy * k];
  }
  update(dets: Detection[], w: number, h: number, minNewScore = 0): Track[] {
    const boxes = dets.map(d => [d.bbox[0], d.bbox[1], d.bbox[0] + d.bbox[2], d.bbox[1] + d.bbox[3]] as [number, number, number, number]);
    const pairs: [number, number, number][] = [];
    this.tracks.forEach((t, ti) => {
      const p = this.predicted(t), th = t.box[3] - t.box[1], [px, py] = anchorOf(p);
      boxes.forEach((b, di) => {
        if (stableClass(t) !== dets[di].class) return;
        const v = Math.max(iou(p, b), iou(t.box, b));
        if (v >= this.minIou) { pairs.push([1 + v, ti, di]); return; }
        const bh = b[3] - b[1], [bx, by] = anchorOf(b);
        const gate = Math.max(th, bh) * Math.min(2, 0.6 + 0.4 * t.missed);   // a walker moves ~1 body height per second
        const dist = Math.hypot(px - bx, py - by);
        if (Math.min(th, bh) / Math.max(th, bh) > 0.5 && dist < gate) pairs.push([1 - dist / gate, ti, di]);
      });
    });
    pairs.sort((a, b) => b[0] - a[0]);
    const usedT = new Set<number>(), usedD = new Set<number>(), seen: Track[] = [];
    for (const [, ti, di] of pairs) {
      if (usedT.has(ti) || usedD.has(di)) continue;
      usedT.add(ti); usedD.add(di);
      const t = this.tracks[ti]; this.apply(t, dets[di], boxes[di], w, h, minNewScore); seen.push(t);
    }
    this.tracks.forEach((t, ti) => { if (!usedT.has(ti)) t.missed++; });
    this.lost.forEach(t => t.missed++);
    this.lost = [...this.lost, ...this.tracks.filter(t => t.missed > this.maxMissed)].filter(t => t.missed <= this.maxMissed + this.keepLost);
    this.tracks = this.tracks.filter(t => t.missed <= this.maxMissed);
    boxes.forEach((b, di) => {
      if (usedD.has(di) || dets[di].score < minNewScore) return;
      const t: Track = this.revive(b, dets[di]) ?? { id: this.nextId++, box: b, votes: {}, confs: [], missed: 0, sightings: 0,
        insideStreak: 0, insideSince: 0, outsideSeen: false, reported: false, reportedAt: -Infinity, partial: false,
        outsideSince: null, vx: 0, vy: 0 };
      this.apply(t, dets[di], b, w, h, minNewScore); this.tracks.push(t); seen.push(t);
    });
    return seen;
  }
  private revive(b: [number, number, number, number], d: Detection): Track | undefined {
    const bh = b[3] - b[1], [bx, by] = anchorOf(b);
    let best: Track | undefined, bestDist = Infinity;
    for (const t of this.lost) {
      if (stableClass(t) !== d.class) continue;
      const th = t.box[3] - t.box[1], [tx, ty] = anchorOf(t.box), dist = Math.hypot(tx - bx, ty - by);
      if (Math.min(th, bh) / Math.max(th, bh) > 0.6 && dist < 0.5 * Math.max(th, bh) && dist < bestDist) { best = t; bestDist = dist; }
    }
    if (best) { this.lost = this.lost.filter(t => t !== best); best.vx = 0; best.vy = 0; }
    return best;
  }
  private apply(t: Track, d: Detection, b: [number, number, number, number], w: number, h: number, minScore: number) {
    if (t.sightings) {
      const k = t.missed + 1;
      t.vx = 0.5 * t.vx + 0.5 * ((b[0] + b[2]) - (t.box[0] + t.box[2])) / 2 / k;
      t.vy = 0.5 * t.vy + 0.5 * (b[3] - t.box[3]) / k;
    }
    t.box = b; t.missed = 0; t.sightings++;
    t.votes[d.class] = (t.votes[d.class] ?? 0) + 1;
    if (d.score >= minScore || !t.confs.length) t.confs = [...t.confs, d.score].slice(-30);
    const m = Math.max(4, Math.min(w, h) * 0.01);
    t.partial = b[0] <= m || b[1] <= m || b[2] >= w - m || b[3] >= h - m;
  }
  reset() { this.tracks = []; this.lost = []; this.nextId = 1; }
}

export function pointInPolygon(x: number, y: number, poly: [number, number][]) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

/** Area of the part of a box inside a polygon (Sutherland–Hodgman; also right for concave zones). */
export function areaInside(box: number[], poly: [number, number][]): number {
  const [x1, y1, x2, y2] = box;
  const sides = [(p: [number, number]) => p[0] - x1, (p: [number, number]) => x2 - p[0],
                 (p: [number, number]) => p[1] - y1, (p: [number, number]) => y2 - p[1]];
  let pts = poly;
  for (const side of sides) {
    const out: [number, number][] = [];
    pts.forEach((a, i) => {
      const b = pts[(i + 1) % pts.length], da = side(a), db = side(b);
      if (da >= 0) out.push(a);
      if ((da >= 0) !== (db >= 0)) { const k = da / (da - db); out.push([a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k]); }
    });
    pts = out;
    if (!pts.length) return 0;
  }
  return Math.abs(pts.reduce((sum, [ax, ay], i) => { const [bx, by] = pts[(i + 1) % pts.length]; return sum + ax * by - bx * ay; }, 0)) / 2;
}

/** In the zone when the feet are, or when at least `overlap` of the box is (people close to a
 *  webcam have their feet out of the picture). Same rule as the Python detector. */
export function personInZone(box: number[], poly: [number, number][], overlap = BROWSER_CONFIG.zoneOverlap): boolean {
  const [ax, ay] = anchorOf(box);
  if (pointInPolygon(ax, ay, poly)) return true;
  const area = (box[2] - box[0]) * (box[3] - box[1]);
  return overlap > 0 && area > 0 && areaInside(box, poly) >= overlap * area - 1e-6;
}

/** Restricted zone kinds: an area on the floor, or a door frame (4 corners) no one should go through. */
export type ZoneKind = "area" | "door";
// same values as the Python detector (DOOR_BEYOND, DOOR_FRONT, DOOR_TALLER)
const DOOR_BEYOND = 0.6, DOOR_FRONT = 0.1, DOOR_TALLER = 1.3;

/** [top-left, top-right, bottom-left, bottom-right] of a door drawn with 4 corners; the bottom two
 *  are the threshold on the floor. */
export function doorFrame(poly: [number, number][]) {
  const pts = [...poly].sort((a, b) => a[1] - b[1]);
  const [tl, tr] = pts.slice(0, 2).sort((a, b) => a[0] - b[0]), [bl, br] = pts.slice(2).sort((a, b) => a[0] - b[0]);
  return [tl, tr, bl, br] as const;
}
const xAt = (a: [number, number], b: [number, number], y: number) => (b[1] === a[1] ? a[0] : a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]));

/** In a door when standing in its opening: feet on the threshold or just beyond it (going through),
 *  between the posts, at the size of a person at the door. Someone walking past in front of the door
 *  has their feet lower in the picture and looks taller than the door. Same rule as the Python detector. */
export function personInDoor(box: number[], poly: [number, number][]): boolean {
  if (poly.length !== 4) return false;
  const [tl, tr, bl, br] = doorFrame(poly);
  const doorH = ((bl[1] - tl[1]) + (br[1] - tr[1])) / 2;
  if (doorH <= 0) return false;
  const [ax, ay] = anchorOf(box);
  const k = br[0] !== bl[0] ? Math.min(1, Math.max(0, (ax - bl[0]) / (br[0] - bl[0]))) : 0.5;
  const threshold = bl[1] + (br[1] - bl[1]) * k;
  if (ay < threshold - DOOR_BEYOND * doorH || ay > threshold + DOOR_FRONT * doorH) return false;
  const left = xAt(tl, bl, ay), right = xAt(tr, br, ay);
  if (ax < left || ax > right || box[3] - box[1] > DOOR_TALLER * doorH) return false;
  return Math.max(0, Math.min(box[2], right) - Math.max(box[0], left)) >= 0.5 * (box[2] - box[0]);
}

/** Area zones and door zones. */
export function inZone(box: number[], poly: [number, number][], kind: ZoneKind = "area", overlap = BROWSER_CONFIG.zoneOverlap) {
  return kind === "door" ? personInDoor(box, poly) : personInZone(box, poly, overlap);
}

const EDGE_GRACE_SECONDS = 1;
/** Update the tracks seen in one analysed picture; return those whose entry is confirmed now.
 *  People first seen inside are reported too (the event says so, and the server then asks an
 *  officer to confirm). `now` is in seconds; `runStart` is when monitoring started. */
/** Where a person stands with respect to ONE zone. A Track holds it for a single zone; with
 *  several zones on the same picture, each (person, zone) pair gets its own (see `state`). */
export interface ZoneState {
  insideStreak: number; insideSince: number; outsideSeen: boolean; reported: boolean; reportedAt: number;
  outsideSince: number | null;
}
export const newZoneState = (): ZoneState =>
  ({ insideStreak: 0, insideSince: 0, outsideSeen: false, reported: false, reportedAt: -Infinity, outsideSince: null });

export function crossingsInFrame(seen: Track[], poly: [number, number][], now: number, cfg: BrowserConfig = BROWSER_CONFIG, runStart = 0,
                                 state: (t: Track) => ZoneState = t => t, kind: ZoneKind = "area"): Track[] {
  const confirmed: Track[] = [];
  for (const t of seen) {
    const st = state(t);
    // came into view at the image edge after the first second: they walked in
    if (t.sightings === 1 && t.partial && now - runStart >= EDGE_GRACE_SECONDS) st.outsideSeen = true;
    if (!inZone(t.box, poly, kind, cfg.zoneOverlap)) {
      st.outsideSeen = true; st.insideStreak = 0;
      if (st.outsideSince === null) st.outsideSince = now;
      if (st.reported && now - st.outsideSince >= cfg.reentrySeconds && now - st.reportedAt >= cfg.cooldownSeconds) st.reported = false;
      continue;
    }
    st.outsideSince = null;
    if (st.insideStreak++ === 0) st.insideSince = now;
    const longEnough = cfg.confirmSeconds > 0 && st.insideStreak >= 2 && now - st.insideSince >= cfg.confirmSeconds - 1e-6;
    if (!st.reported && (st.insideStreak >= cfg.confirmFrames || longEnough)) { st.reported = true; st.reportedAt = now; confirmed.push(t); }
  }
  return confirmed;
}

/** Decides when the next picture should be analysed.
 *
 *  Browsers report each new video picture through requestVideoFrameCallback. Counting those
 *  reports (not comparing their timestamps, which a webcam stream may leave at 0 in Safari)
 *  avoids analysing the same picture twice. When the browser stops reporting pictures (no
 *  support, a hidden page, or a camera stream it does not report), the gate lets every pass
 *  through, so detection can never stall on a picture that never changes. */
export class FrameGate {
  private seq = 0; private analysedSeq = -1; private lastReport = -Infinity;
  constructor(private silentMs = 250) {}
  /** a new picture is on screen (call from requestVideoFrameCallback) */
  frame(nowMs: number) { this.seq++; this.lastReport = nowMs; }
  /** true when there is a picture not yet analysed, or the browser is not reporting pictures */
  ready(nowMs: number) { return this.seq !== this.analysedSeq || nowMs - this.lastReport > this.silentMs; }
  analysed() { this.analysedSeq = this.seq; }
  reset() { this.seq = 0; this.analysedSeq = -1; this.lastReport = -Infinity; }
}

/** How long a box stays on screen after the model last saw the person. At least half a second,
 *  and 3 analysis intervals when the AI is slow (a computer without graphics acceleration
 *  analyses about one picture a second), so boxes don't blink off between analyses. */
export function boxHoldSeconds(analysisIntervalS: number) {
  return Math.min(3, Math.max(0.5, 3 * analysisIntervalS));
}

/** Mirror view. A camera that faces you (a laptop's built-in camera, FaceTime HD, a front camera)
 *  is shown like a mirror, as FaceTime and Photo Booth do: raise your right hand and it is on the
 *  right of the picture. Security cameras, other cameras and video files are shown as filmed
 *  (the camera's left is on the left). The browser camera can be switched with "Mirror". */
export function autoMirror(label: string, facingMode?: string): boolean {
  if (/facetime|built-?in|integr|front|intern|isight/i.test(label)) return true;
  return facingMode === "user" && !/usb|ip ?cam|security|cctv|capture|hdmi|obs|virtual|iphone/i.test(label);
}
