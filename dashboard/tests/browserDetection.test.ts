// Browser detection logic. Run: npm test (in dashboard/)
import assert from "node:assert/strict";
import {
  BROWSER_CONFIG, Detection, FrameGate, Tracker, boxHoldSeconds, crossingsInFrame, personInZone,
  kindOf, suppressPhonePersonFalsePositives,
} from "../src/browserDetection";

let passed = 0;
const test = (name: string, fn: () => void) => {
  try { fn(); passed++; } catch (err) { console.error(`FAIL ${name}`); throw err; }
};
const person = (x: number, y: number, w: number, h: number, score = 0.8): Detection => ({ bbox: [x, y, w, h], class: "person", score });
const W = 1280, H = 720;
const LEFT_STRIP: [number, number][] = [[20, 40], [370, 30], [372, 660], [15, 667]];   // "New zone 2" at 1280×720

test("frame gate: analyses each new picture once", () => {
  const g = new FrameGate();
  g.frame(0); assert.equal(g.ready(1), true); g.analysed();
  assert.equal(g.ready(10), false);                       // same picture, reports still coming
  g.frame(33); assert.equal(g.ready(34), true);
});

test("frame gate: never stalls when the browser stops reporting pictures (Safari webcam bug)", () => {
  const g = new FrameGate();
  g.frame(0); g.analysed();                               // one report, then none (or identical timestamps)
  assert.equal(g.ready(100), false);
  assert.equal(g.ready(300), true);                       // analyses anyway after 250 ms of silence
  g.analysed(); assert.equal(g.ready(301), true);         // and keeps going on every pass
});

test("frame gate: works when the browser has no frame reports at all", () => {
  const g = new FrameGate();
  for (let i = 0; i < 5; i++) { assert.equal(g.ready(i), true); g.analysed(); }
});

test("box hold: half a second normally, longer when the AI is slow", () => {
  assert.equal(boxHoldSeconds(0.03), 0.5);
  assert.ok(Math.abs(boxHoldSeconds(0.6) - 1.8) < 1e-9);                // CPU-only computer: boxes don't blink
  assert.equal(boxHoldSeconds(5), 3);
});

test("tracker keeps one ID for a person sitting close to the webcam", () => {
  const t = new Tracker();
  const ids = new Set<number>();
  for (let i = 0; i < 60; i++) {
    const jitter = (i % 5) * 6;                            // the model's box wobbles
    const seen = i % 7 === 3 ? [] : t.update([person(150 + jitter, 60 - jitter / 2, 700 - jitter, 660 + jitter / 2)], W, H, 0.35);
    seen.forEach(s => ids.add(s.id));
  }
  assert.deepEqual([...ids], [1]);
});

test("weak boxes keep a known person but don't start a new one", () => {
  const t = new Tracker();
  assert.equal(t.update([person(100, 100, 300, 500, 0.25)], W, H, 0.35).length, 0);
  t.update([person(100, 100, 300, 500, 0.6)], W, H, 0.35);
  assert.equal(t.update([person(105, 100, 300, 500, 0.25)], W, H, 0.35)[0].id, 1);
});

test("close-up person covering part of the left zone is in it (feet out of the picture)", () => {
  assert.equal(personInZone([150, 60, 800, 720], LEFT_STRIP), true);    // ~30% of the box inside
  assert.equal(personInZone([300, 60, 1200, 720], LEFT_STRIP), false);  // only 7% of the box inside
});

test("a person first seen inside is reported once, then not again within the cooldown", () => {
  const t = new Tracker();
  let reports = 0;
  for (let i = 0; i < 30; i++) {
    const seen = t.update([person(30, 60, 300, 600)], W, H, 0.35);
    reports += crossingsInFrame(seen, LEFT_STRIP, i / 30, BROWSER_CONFIG).length;
  }
  assert.equal(reports, 1);
  // walks out, waits 3 s, walks back in: still within the cooldown (5 min) → no new alert
  const xs = [...Array.from({ length: 40 }, (_, i) => 30 + i * 20), ...Array(90).fill(810), ...Array.from({ length: 40 }, (_, i) => 810 - i * 20)];
  xs.forEach((x, i) => { reports += crossingsInFrame(t.update([person(x, 60, 300, 600)], W, H, 0.35), LEFT_STRIP, 1 + i / 30, BROWSER_CONFIG).length; });
  assert.equal(t.tracks.length, 1);
  assert.equal(reports, 1);
});

test("walking into the zone is reported as an entry from outside", () => {
  const t = new Tracker();
  const confirmed = [];
  for (let i = 0; i < 40; i++) {
    const x = 900 - i * 25;
    confirmed.push(...crossingsInFrame(t.update([person(x, 100, 250, 560)], W, H, 0.35), LEFT_STRIP, 2 + i / 15, BROWSER_CONFIG, 0));
  }
  assert.equal(confirmed.length, 1);
  assert.equal(confirmed[0].outsideSeen, true);
});

test("a phone held up to the camera is not a person", () => {
  const out = suppressPhonePersonFalsePositives([person(100, 100, 200, 300, 0.5), { bbox: [100, 100, 200, 300], class: "cell phone", score: 0.7 }]);
  assert.deepEqual(out.map(d => d.class), ["cell phone"]);
});

test("human and non-human kinds", () => {
  assert.deepEqual(["person", "dog", "car", "chair", "cell phone"].map(kindOf), ["human", "animal", "vehicle", "object", "object"]);
});

test("a dog next to a person gets its own track and never takes the person's ID", () => {
  const t = new Tracker();
  t.update([person(100, 100, 300, 500), { bbox: [120, 400, 200, 200], class: "dog", score: 0.8 }], W, H, 0.35);
  const seen = t.update([person(110, 100, 300, 500), { bbox: [130, 400, 200, 200], class: "dog", score: 0.8 }], W, H, 0.35);
  assert.deepEqual(seen.map(s => [s.id, Object.keys(s.votes)[0]]).sort(), [[1, "person"], [2, "dog"]]);
});

test("an alert needs 3 analysed pictures in the zone, however far apart", () => {
  const t = new Tracker(), at = [0, 1, 2], got: number[] = [];
  at.forEach((sec, i) => { if (crossingsInFrame(t.update([person(30, 60, 300, 600)], W, H, 0.35), LEFT_STRIP, sec, BROWSER_CONFIG).length) got.push(i + 1); });
  assert.deepEqual(got, [3]);
});

console.log(`${passed} dashboard tests passed`);
