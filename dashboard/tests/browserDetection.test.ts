// Browser detection logic. Run: npm test (in dashboard/)
import assert from "node:assert/strict";
import {
  BROWSER_CONFIG, Detection, FrameGate, Tracker, ZoneState, autoMirror, boxHoldSeconds, newZoneState, crossingsInFrame, personInZone,
  kindOf, suppressPhonePersonFalsePositives, personInDoor,
} from "../src/browserDetection";
import { paintShape, squareAround } from "../src/bodyShape";
import { decodeYolo, focusRect, letterbox, mergeFocus } from "../src/yolo";
import { dueReminders } from "../src/reminders";
import { wallColumns } from "../src/VideoWall";
import { ClipRecorder, packClip, unpackClip } from "../src/clips";
import { NO_FILTER, filterHistory } from "../src/history";
import { computeStats } from "../src/Statistics";
import type { EntryEvent } from "../src/NexGuardDetector";
import { dateText, scheduleText, statusText, timeText, workTimeActive } from "../src/workTime";

let passed = 0;
const pending: Promise<void>[] = [];
const test = (name: string, fn: () => void | Promise<void>) => {
  const fail = (err: unknown) => { console.error(`FAIL ${name}`); process.exitCode = 1; throw err; };
  try {
    const r = fn();
    if (r instanceof Promise) pending.push(r.then(() => { passed++; }, fail)); else passed++;
  } catch (err) { fail(err); }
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

test("body shape: square cut centred on the person box", () => {
  assert.deepEqual(squareAround([100, 50, 300, 450], 1), { x: 0, y: 50, side: 400 });
});

test("body shape: filled body with a solid outline, nothing outside the person's box", () => {
  const N = 20, mask = new Float32Array(N * N), out = new Uint8ClampedArray(N * N * 4);
  for (let y = 4; y < 16; y++) for (let x = 2; x < 18; x++) mask[y * N + x] = 0.9;   // a body 16×12
  const fill = paintShape(mask, out, [21, 112, 239], [0, 0, 10, 20], 1, N);           // box: left half only
  const alpha = (x: number, y: number) => out[(y * N + x) * 4 + 3];
  assert.equal(alpha(5, 10), 80);         // inside the body: light fill
  assert.equal(alpha(2, 10), 255);        // body edge: solid outline
  assert.equal(alpha(9, 10), 255);        // the box edge also closes the outline
  assert.equal(alpha(12, 10), 0);         // body pixel outside the box: belongs to someone else
  assert.equal(alpha(1, 10), 0);          // background
  assert.ok(Math.abs(fill - (8 * 12) / (10 * 20)) < 1e-9);
});

test("YOLO: a 16:9 camera picture fills the 640×384 input with a thin grey band", () => {
  const b = letterbox(1280, 720);
  assert.equal(b.scale, 0.5); assert.equal(b.nw, 640); assert.equal(b.nh, 360); assert.equal(b.padY, 12); assert.equal(b.padX, 0);
});

test("YOLO: output decoded to frame boxes; the weaker of two overlapping person boxes is dropped", () => {
  const n = 3, out = new Float32Array(84 * n);
  const set = (i: number, cx: number, cy: number, w: number, h: number, cls: number, score: number) => {
    out[i] = cx; out[n + i] = cy; out[2 * n + i] = w; out[3 * n + i] = h; out[(4 + cls) * n + i] = score; };
  set(0, 100, 112, 50, 100, 0, 0.9);      // person
  set(1, 102, 112, 50, 100, 0, 0.6);      // same person, weaker box
  set(2, 300, 112, 40, 40, 16, 0.7);      // dog
  const d = decodeYolo(out, n, letterbox(1280, 720), 1280, 720);
  assert.deepEqual(d.map(x => x.class), ["person", "dog"]);
  assert.deepEqual(d[0].bbox, [150, 100, 100, 200]);          // (100-25)/0.5, (112-50-12)/0.5, 50/0.5, 100/0.5
  assert.equal(d[0].score, out[4 * n]);
});

test("reminder after 5 minutes without a decision, then every 5 minutes until treated", () => {
  const at = Date.parse("2026-11-27T10:00:00"), min = 60_000, sent = new Map<string, number>();
  const ev = (id: string, status = "pending", recordedAt = "2026-11-27T10:00:00") => ({ id, status, timestamp: "2026-11-25T23:00:00", recordedAt });
  const events = [ev("A"), ev("B", "on_hold"), ev("C", "pending", "2026-11-27T10:03:00")];
  const ids = (now: number) => dueReminders(events, sent, now, 5).map(e => e.id);
  assert.deepEqual(ids(at + 4 * min), []);                // not yet
  assert.deepEqual(ids(at + 5 * min), ["A"]);             // 5 min: reminded (on hold = already treated)
  assert.deepEqual(ids(at + 6 * min), []);                // not every check
  assert.deepEqual(ids(at + 8 * min), ["C"]);
  assert.deepEqual(ids(at + 10 * min), ["A"]);            // still untreated 5 min later: again
  events[0].status = "resolved";
  assert.deepEqual(ids(at + 20 * min), ["C"]);
});

test("zone zoom: a small zone is analysed enlarged, a big one isn't", () => {
  const strip: [number, number][] = [[20, 40], [230, 35], [232, 500], [22, 505]];    // left strip of a 1280×720 picture
  const r = focusRect(strip, 1280, 720)!;
  assert.ok(r[0] === 0 && r[2] > 232 && r[3] > 505 && r[2] < 400);                  // the zone plus a margin
  assert.equal(focusRect([[0, 0], [1000, 0], [1000, 700], [0, 700]], 1280, 720), undefined);
});

test("zone zoom: adds people only the enlarged view found, without doubling known ones", () => {
  const full: Detection[] = [person(100, 100, 300, 600)];
  const part: Detection[] = [
    person(110, 100, 150, 400),          // the same person, cut by the zoom's edge → dropped
    person(500, 300, 40, 90, 0.4),       // a distant person only the zoom saw → added
  ];
  assert.deepEqual(mergeFocus(full, part).map(d => d.bbox[0]), [100, 500]);
});

test("built-in cameras are mirrored, security cameras are not", () => {
  assert.equal(autoMirror("FaceTime HD Camera"), true);
  assert.equal(autoMirror("MacBook Pro Camera (Built-in)"), true);
  assert.equal(autoMirror("Integrated Webcam"), true);
  assert.equal(autoMirror("Front Camera", "user"), true);
  assert.equal(autoMirror("Logitech BRIO", "user"), true);          // a webcam facing you
  assert.equal(autoMirror("USB Security Camera", "user"), false);
  assert.equal(autoMirror("HD USB Camera"), false);
  assert.equal(autoMirror("Hikvision IP Camera"), false);
  assert.equal(autoMirror("iPhone Camera", "user"), false);         // Continuity Camera films the room
});

test("work time: schedule, switch, night shift, live text", () => {
  const w = { enabled: true, start: "08:00", end: "17:00", days: [0, 1, 2, 3, 4] };
  const mon = new Date(2026, 10, 30, 15, 47);                      // Monday 30/11/2026 15:47
  assert.equal(dateText(mon) + " " + timeText(mon), "30/11/2026 15:47");
  assert.equal(workTimeActive(mon, w), true);
  assert.equal(workTimeActive(new Date(2026, 10, 30, 17, 0), w), false);
  assert.equal(workTimeActive(new Date(2026, 10, 29, 10, 0), w), false);   // Sunday
  assert.equal(workTimeActive(mon, { ...w, enabled: false }), false);       // switched off during work hours
  assert.equal(statusText(mon, w), "Active now, until 17:00.");
  assert.equal(statusText(new Date(2026, 10, 30, 18, 0), w), "Not active now. Next: tomorrow at 08:00.");
  assert.equal(statusText(new Date(2026, 11, 4, 18, 0), w), "Not active now. Next: Monday at 08:00.");     // Friday evening
  assert.equal(scheduleText(w), "08:00–17:00, Mon–Fri");
  const night = { enabled: true, start: "22:00", end: "06:00", days: [0] };
  assert.equal(workTimeActive(new Date(2026, 11, 1, 5, 0), night), true);   // Tuesday 05:00, shift began Monday
  assert.equal(workTimeActive(new Date(2026, 11, 1, 23, 0), night), false);
});

test("two zones on the same picture: each person is reported once per zone", () => {
  const left: [number, number][] = [[0, 0], [400, 0], [400, 720], [0, 720]];
  const right: [number, number][] = [[880, 0], [1280, 0], [1280, 720], [880, 720]];
  const states = new Map<string, Map<number, ZoneState>>();
  const stateIn = (z: string) => (t: { id: number }) => {
    const m = states.get(z) ?? new Map<number, ZoneState>(); states.set(z, m);
    if (!m.has(t.id)) m.set(t.id, newZoneState());
    return m.get(t.id)!;
  };
  const tr = new Tracker(), events: string[] = [];
  // person A walks into the left zone, person B into the right zone, at the same time
  for (let i = 0; i < 20; i++) {
    const seen = tr.update([person(500 - i * 20, 300, 80, 300, 0.9), person(700 + i * 20, 300, 80, 300, 0.9)], W, H, 0.35);
    for (const [name, poly] of [["left", left], ["right", right]] as const)
      for (const t of crossingsInFrame(seen, poly, i / 10, BROWSER_CONFIG, 0, stateIn(name))) events.push(`${t.id}:${name}`);
  }
  assert.deepEqual(events.sort(), ["1:left", "2:right"]);
});

test("door zones: going through the door counts, walking past in front of it does not", () => {
  // door frame at 1280×720: top at y 160, threshold on the floor at y 560, posts at x 560 and 720
  const door: [number, number][] = [[560, 160], [720, 160], [720, 560], [560, 560]];
  const at = (cx: number, feet: number, h: number) => [cx - h * 0.18, feet - h, cx + h * 0.18, feet];
  assert.ok(personInDoor(at(640, 560, 360), door));             // on the threshold
  assert.ok(personInDoor(at(640, 450, 260), door));             // just beyond it: going through
  assert.ok(!personInDoor(at(640, 700, 600), door));            // in front, closer to the camera
  assert.ok(!personInDoor(at(400, 560, 360), door));            // beside the door
  // a walker crossing the picture in front of the door, then one going through it
  const tr = new Tracker(), past: number[] = [], through: number[] = [];
  for (let i = 0; i < 16; i++) {
    const seen = tr.update([person(100 + i * 70, 100, 200, 600, 0.9)], W, H, 0.35);
    for (const t of crossingsInFrame(seen, door, i / 10, BROWSER_CONFIG, 0, undefined, "door")) past.push(t.id);
  }
  const tr2 = new Tracker();
  for (let i = 0; i < 12; i++) {
    const feet = 700 - i * 18, h = 460 - i * 14;
    const seen = tr2.update([person(640 - h * 0.18, feet - h, h * 0.36, h, 0.9)], W, H, 0.35);
    for (const t of crossingsInFrame(seen, door, i / 10, BROWSER_CONFIG, 0, undefined, "door")) through.push(t.id);
  }
  assert.deepEqual(past, []);
  assert.deepEqual(through, [1]);
});

test("video wall: as many screens as cameras, in a grid that fits them", () => {
  assert.deepEqual([1, 2, 3, 4, 5, 6, 9, 10, 16].map(wallColumns), [1, 2, 2, 2, 3, 3, 3, 4, 4]);
});

const ev = (id: string, over: Partial<EntryEvent>): EntryEvent => ({
  id, zoneId: "z1", zoneName: "Server room", trackId: 1, category: "human", detectedClass: "person", timestamp: "2026-11-30T10:00:00",
  meanConfidence: 0.9, partiallyVisible: false, appearedInside: false, recommendation: "Notify", reason: "No badge.", evidence: [],
  snapshot: "", status: "resolved", recordedAt: "2026-11-30T10:00:00", ...over,
});

test("decision history: search and filters", () => {
  const list = [
    ev("EVT-1", { finalDecision: "Notify", reviewer: "sara", camera: "Gate" }),
    ev("EVT-2", { zoneName: "Lab", recommendation: "Escalate", finalDecision: "Ignore", reviewer: "omar", overrideReason: "cleaner", timestamp: "2026-11-28T22:00:00", clip: "/c" }),
    ev("EVT-3", { finalDecision: "Escalate", recommendation: "Escalate", reviewer: "sara", timestamp: "2026-11-29T23:30:00" }),
  ];
  const ids = (f: Partial<typeof NO_FILTER>) => filterHistory(list, { ...NO_FILTER, ...f }).map(e => e.id);
  assert.deepEqual(ids({}), ["EVT-1", "EVT-2", "EVT-3"]);
  assert.deepEqual(ids({ text: "cleaner" }), ["EVT-2"]);                // override reason
  assert.deepEqual(ids({ text: "gate sara" }), ["EVT-1"]);              // every word must match
  assert.deepEqual(ids({ officer: "sara", from: "2026-11-29" }), ["EVT-1", "EVT-3"]);
  assert.deepEqual(ids({ to: "2026-11-29" }), ["EVT-2", "EVT-3"]);
  assert.deepEqual(ids({ overridden: true }), ["EVT-2"]);
  assert.deepEqual(ids({ video: true }), ["EVT-2"]);
  assert.deepEqual(ids({ ai: "Escalate", final: "Escalate" }), ["EVT-3"]);
  assert.deepEqual(ids({ zone: "Lab", camera: "Gate" }), []);
});

test("statistics: entries per day, zones, hours, response and agreement", () => {
  const now = new Date(2026, 10, 30, 18, 0);
  const st = computeStats([
    ev("A", { finalDecision: "Notify", reviewer: "sara", decidedAt: "2026-11-30T10:02:00" }),                  // 2 min, agreed
    ev("B", { recommendation: "Escalate", finalDecision: "Ignore", reviewer: "sara", decidedAt: "2026-11-30T10:10:00", timestamp: "2026-11-29T10:00:00", recordedAt: "2026-11-30T10:00:00" }),
    ev("C", { status: "pending", timestamp: "2026-11-30T22:15:00", camera: "Gate" }),
    ev("D", { timestamp: "2026-10-01T10:00:00" }),                                                               // outside 7 days
    ev("E", { category: "animal" }),
  ], 7, now);
  assert.equal(st.total, 3); assert.equal(st.days.length, 7); assert.equal(st.days[6].day, "2026-11-30");
  assert.deepEqual(st.days[6].counts, { Notify: 2 }); assert.deepEqual(st.days[5].counts, { Escalate: 1 });
  assert.equal(st.escalations, 1); assert.equal(st.waiting, 1); assert.equal(st.agreement, 50);
  assert.equal(st.medianResponse, 360);                                                                        // 2 and 10 min
  assert.deepEqual(st.byZone, [["Server room", 3]]); assert.equal(st.byHour[10], 2); assert.equal(st.byHour[22], 1);
  assert.deepEqual(st.officers, [{ name: "sara", decided: 2, median: 360, overrides: 1 }]);
});

test("event clips: 5 s before and 10 s after, packed and read back", async () => {
  const sent: Blob[] = [];
  const rec = new ClipRecorder(async (_id, clip) => { sent.push(clip); });
  for (let t = 0; t <= 30; t = +(t + 0.05).toFixed(2)) {                    // 20 analyses per second
    if (t === 10) rec.start("EVT-1", t, Promise.resolve(true));
    if (rec.due(t)) rec.add(t, new Blob([new Uint8Array([0xff, 0xd8, t * 10 & 255])]));
    rec.tick(t);
  }
  await new Promise(r => setTimeout(r, 10));
  assert.equal(sent.length, 1);
  const buf = await sent[0].arrayBuffer();
  const URLs = globalThis.URL as unknown as { createObjectURL: (b: Blob) => string; revokeObjectURL: (u: string) => void };
  const made: string[] = [], orig = URLs.createObjectURL;
  URLs.createObjectURL = () => { made.push(`blob:${made.length}`); return made[made.length - 1]; };
  const clip = unpackClip(buf);
  URLs.createObjectURL = orig;
  assert.ok(clip.times[0] >= -5.01 && clip.times[0] <= -4.8, `starts ${clip.times[0]}`);
  assert.ok(clip.times[clip.times.length - 1] >= 9.8, `ends ${clip.times[clip.times.length - 1]}`);
  assert.ok(Math.abs(clip.times.length - 120) <= 2, `${clip.times.length} pictures at 8 per second`);
  assert.equal(clip.times[clip.entry], 0);
  const none: Blob[] = [];
  const rec2 = new ClipRecorder(async (_id, c) => { none.push(c); });
  rec2.start("EVT-2", 0, Promise.resolve(false));                            // not kept by the server: no clip
  rec2.add(0, new Blob([new Uint8Array([0xff, 0xd8])])); rec2.tick(11);
  await new Promise(r => setTimeout(r, 10));
  assert.equal(none.length, 0);
  assert.equal((await packClip([{ t: 0, blob: new Blob(["ab"]) }], 0).text()).split("\n")[0], "NXCLIP1");
});

void Promise.all(pending).then(() => console.log(`${passed} dashboard tests passed`));
