/**
 * Live camera: watches this computer's camera (or a recorded video) in the browser. The AI
 * (YOLO11n) runs in the browser; when a person is in a restricted zone the event goes to the
 * server, which decides the response with the same rules as the security-camera detector.
 * Works in Safari, Chrome, Edge and Firefox.
 */
import React, { useEffect, useRef, useState } from "react";
import type { EntryEvent, Zone } from "./NexGuardDetector";
import {
  BROWSER_CONFIG, FrameGate, Kind, Track, Tracker, anchorOf, autoMirror, boxHoldSeconds, crossingsInFrame,
  ZoneState, doorFrame, inZone, kindOf, newZoneState, stableClass, suppressPhonePersonFalsePositives,
} from "./browserDetection";
import { BodyShape, ShapeFinder, loadBodyShape } from "./bodyShape";
import { Detector, focusRect, loadYolo } from "./yolo";
import { ClipRecorder } from "./clips";
import { withAlpha, zoneColor } from "./zones";

// people are blue (the zone is red); non-human things have their own colours
const KIND_COLOR: Record<Kind, string> = { human: "#1570EF", animal: "#F79009", vehicle: "#7A5AF8", object: "#667085" };
const HUMAN_RGB: [number, number, number] = [21, 112, 239];
const KIND_LABEL: Record<Kind, string> = { human: "person", animal: "animal", vehicle: "vehicle", object: "non-human" };
const SNAPSHOT_MAX_WIDTH = 1280;
// body shapes are updated at most this often (~16 times a second); in between they move with the
// box. Updating them on every analysis would cost about a third of the AI speed.
const SHAPE_EVERY_SECONDS = 0.06;
const MAX_AHEAD_SECONDS = 0.1;                // boxes are moved on by the person's speed for at most this long
// used when the server has no zones (dashboard opened without the NexGuard server)
const TEST_ZONE: Zone = { id: "browser-test", name: "Restricted zone", polygon: [[0.02, 0.05], [0.3, 0.05], [0.3, 0.95], [0.02, 0.95]],
  permittedHours: [["08:00", "18:00"]], requiresAccessRecord: true, animalResponse: "Notify" };

const pad = (n: number) => String(n).padStart(2, "0");
const localISO = (d: Date) =>
  `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
const hms = (iso: string) => iso.slice(11, 19);
const eventId = (d: Date) => {
  const rnd = Array.from(crypto.getRandomValues(new Uint8Array(5)), b => b.toString(16).padStart(2, "0")).join("");
  return `EVT-${localISO(d).replace(/[-:]/g, "").replace("T", "-")}-${rnd}`;
};
const sleep = (ms: number) => new Promise(r => setTimeout(r, ms));

/** A reported person, followed while they stay in the zone: time in zone and the second snapshot.
 *  Times are on the detection clock (camera: seconds since page load; video: video time). */
interface Follow {
  trackId: number; eventId: string; zone: Zone; entered: number; lastInside: number; lastSeen: number;
  shot2: boolean; written: number; saved: Promise<boolean>; queue: Promise<unknown>;
}
const STAY_WRITE_EVERY = 5;                   // seconds between time-in-zone updates to the server
const LOST_SECONDS = 2;                       // not seen for this long: they left
const secs = (s: number) => (s < 60 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${pad(Math.round(s % 60))} s`);

interface Motion { box: number[]; at: number; seenAt: number; vx: number; vy: number; shown: number[] | null }
interface Entry { id: string; time: string; text: string; color: string }
type Source = "camera" | "file" | null;

const card: React.CSSProperties = { background: "white", borderRadius: 12, padding: 20, boxShadow: "0 1px 3px rgba(16,24,40,.1)", marginBottom: 20 };
const btn = (primary: boolean): React.CSSProperties => ({ padding: "10px 18px", borderRadius: 8, fontSize: 14, fontWeight: 600, cursor: "pointer",
  border: primary ? "none" : "1px solid #D0D5DD", background: primary ? "#1570EF" : "white", color: primary ? "white" : "#344054" });
const select: React.CSSProperties = { padding: "8px 10px", border: "1px solid #D0D5DD", borderRadius: 8, fontSize: 14, background: "white" };

/** Readable reason a camera could not start, with what to do in each browser. */
function cameraProblem(err: unknown): string {
  const name = (err as { name?: string })?.name ?? "";
  if (name === "NotAllowedError" || name === "SecurityError")
    return "Camera access was refused. Safari: Safari menu → Settings for This Website → Camera → Allow. " +
      "Chrome/Edge: click the camera icon in the address bar → Allow. Firefox: click the camera icon left of the address. Then press the button again.";
  if (name === "NotFoundError" || name === "OverconstrainedError") return "No camera was found. Connect a camera, or choose another one in the list.";
  if (name === "NotReadableError" || name === "AbortError")
    return "The camera is busy. Close other apps that use it (FaceTime, Zoom, Teams, or a camera watched on the Cameras page) and try again.";
  return "The camera could not be started. Reload the page and try again.";
}

export default function CameraMonitor({ zones, server, onLocalEvent, stayLimitSeconds = 60, secondSnapshotSeconds = 2, watching = 0, onOpenCameras }: {
  zones: Zone[]; server: boolean; onLocalEvent: (ev: EntryEvent) => void;
  watching?: number; onOpenCameras?: () => void;    // cameras watched by the NexGuard computer (Cameras page)
  /** from the server settings: a stay this long escalates; the second picture is taken this long after entry */
  stayLimitSeconds?: number; secondSnapshotSeconds?: number;
}) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const frameRef = useRef<HTMLCanvasElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const fileUrlRef = useRef<string | null>(null);
  const detectorRef = useRef<{ ready: Promise<Detector> } | null>(null);
  const framesRef = useRef(0);                // pictures the camera delivered (for the camera fps)
  const trackerRef = useRef(new Tracker());
  const gateRef = useRef(new FrameGate());
  const motionRef = useRef(new Map<number, Motion>());
  const intervalRef = useRef(0.05);           // seconds between analyses (smoothed), for the box hold time
  const loopIdRef = useRef(0);
  const frameCbRef = useRef(0);
  const shapeFinderRef = useRef<Promise<ShapeFinder | null> | null>(null);
  const shapesRef = useRef(new Map<number, BodyShape>());
  const shapesAtRef = useRef(-Infinity);
  const followRef = useRef(new Map<string, Follow>());      // key: "person|zone"
  // mirror view: the picture is flipped BEFORE the AI sees it, so the boxes, the zone, the snapshots
  // and the zone editor all use the same (mirrored) picture
  const [mirror, setMirror] = useState(false);
  const mirrorRef = useRef(false);
  const cameraLabelRef = useRef("");
  const stayCfg = useRef({ limit: stayLimitSeconds, shot: secondSnapshotSeconds });
  stayCfg.current = { limit: stayLimitSeconds, shot: secondSnapshotSeconds };

  // every zone is watched at the same time (or one chosen zone); each keeps its colour
  const usable = zones.length ? zones : [TEST_ZONE];
  const [zoneId, setZoneId] = useState(() => localStorage.getItem("nexguard.cameraZones") ?? "all");
  const watched = usable.filter(z => zoneId === "all" || z.id === zoneId);
  const shown = watched.length ? watched : usable;
  const colorOf = (z: Zone) => zoneColor(Math.max(0, usable.findIndex(u => u.id === z.id)));
  const zonesRef = useRef(shown); zonesRef.current = shown;
  const colorRef = useRef(colorOf); colorRef.current = colorOf;
  // (zone, person) → where that person stands with respect to that zone
  const zoneStatesRef = useRef(new Map<string, Map<number, ZoneState>>());
  const stateIn = (zid: string) => (t: Track) => {
    let m = zoneStatesRef.current.get(zid);
    if (!m) zoneStatesRef.current.set(zid, m = new Map());
    let st = m.get(t.id);
    if (!st) m.set(t.id, st = newZoneState());
    return st;
  };

  const [source, setSource] = useState<Source>(null);
  const [cameras, setCameras] = useState<MediaDeviceInfo[]>([]);
  const [cameraId, setCameraId] = useState("");
  const [model, setModel] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [backend, setBackend] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [rates, setRates] = useState({ view: 0, ai: 0 });
  const [inView, setInView] = useState<Record<Kind, number>>({ human: 0, animal: 0, vehicle: 0, object: 0 });
  const [rateCam, setRateCam] = useState(0);
  const [showShape, setShowShape] = useState(() => localStorage.getItem("nexguard.shape") !== "off");
  const showShapeRef = useRef(showShape); showShapeRef.current = showShape;
  const [entries, setEntries] = useState<Entry[]>([]);

  /** Body-shape model, loaded once; null when it can't run (the boxes are then drawn as before). */
  const shapeFinder = () => (shapeFinderRef.current ??= loadBodyShape().catch(err => {
    console.error("Body shapes are not available; showing boxes only", err); return null; }));

  /** The AI, loaded once (graphics card when the browser offers WebGPU, else the processor). */
  const ensureModel = () => {
    if (!detectorRef.current) {
      setModel("loading");
      const ready = loadYolo();
      detectorRef.current = { ready };
      ready.then(d => { if (detectorRef.current?.ready === ready) { setModel("ready"); setBackend(d.backend); } },
        err => { console.error(err); if (detectorRef.current?.ready === ready) { setModel("error"); detectorRef.current = null; } });
    }
    return detectorRef.current.ready;
  };

  /* ---------- event clips: 5 s before and 10 s after each entry, sent to the server ---------- */
  const clipRef = useRef(new ClipRecorder(async (eventId, clip) => {
    for (let attempt = 1; attempt <= 3; attempt++) {
      const r = await fetch(`/api/events/${encodeURIComponent(eventId)}/clip`, { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: clip }).catch(() => null);
      if (r && (r.ok || r.status === 409 || r.status === 404 || r.status === 413)) return;
      await sleep(2000 * attempt);
    }
  }));
  const clipCanvasRef = useRef<HTMLCanvasElement | null>(null);
  /** The picture as officers saw it (zones, people boxes and shapes), 640 px wide, for the clips. */
  const clipPicture = (frame: HTMLCanvasElement, people: Track[], clock: number) => {
    const rec = clipRef.current;
    if (!rec.due(clock)) return;
    const w = frame.width, h = frame.height, scale = Math.min(1, 640 / w);
    const c = (clipCanvasRef.current ??= document.createElement("canvas"));
    c.width = Math.round(w * scale); c.height = Math.round(h * scale);
    const ctx = c.getContext("2d")!;
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.drawImage(frame, 0, 0);
    zonesRef.current.forEach(z => drawZone(ctx, z, w, h));
    people.forEach(t => drawBox(ctx, t, w, t.box, shapesRef.current.get(t.id)));
    const picture = rec.add(clock, new Blob());                    // keeps the timing; the JPEG follows
    c.toBlob(b => { if (b) picture.blob = b; }, "image/jpeg", 0.65);
  };

  /* ---------- sources ---------- */
  const stop = () => {
    loopIdRef.current++;
    clipRef.current.finishAll();
    endAllStays("stopped"); zoneStatesRef.current.clear();
    streamRef.current?.getTracks().forEach(t => t.stop());
    streamRef.current = null;
    const v = videoRef.current;
    if (v) { v.pause(); v.srcObject = null; v.removeAttribute("src"); v.load(); }
    if (fileUrlRef.current) URL.revokeObjectURL(fileUrlRef.current);
    fileUrlRef.current = null;
    trackerRef.current.reset(); gateRef.current.reset(); motionRef.current.clear(); shapesRef.current.clear();
    setSource(null); setRates({ view: 0, ai: 0 }); setRateCam(0); setInView({ human: 0, animal: 0, vehicle: 0, object: 0 });
    const c = canvasRef.current; c?.getContext("2d")?.clearRect(0, 0, c.width, c.height);
  };
  useEffect(() => () => stop(), []);
  // The NexGuard computer now watches this same camera (Cameras page): one camera, one detector, no double events
  const sourceNow = useRef(source); sourceNow.current = source;
  useEffect(() => {
    const onTaken = () => {
      if (sourceNow.current !== "camera") return;
      stop();
      setProblem("The live camera was stopped: the NexGuard computer now watches this camera (Cameras page), so people are not reported twice.");
    };
    window.addEventListener("nexguard-stop-browser-camera", onTaken);
    return () => window.removeEventListener("nexguard-stop-browser-camera", onTaken);
  }, []);

  const startCamera = async (deviceId?: string) => {
    setProblem("");
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      setProblem(`Browsers only allow the camera on https:// pages or on localhost. Open http://localhost:${location.port || 80} on this computer instead of ${location.host}.`);
      return;
    }
    setBusy(true);
    const modelReady = ensureModel();               // download the AI while the camera starts
    try {
      stop();
      // HD, and 60 pictures a second when the camera can (most laptop cameras give 30)
      const size = { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 60 } };
      let stream = await navigator.mediaDevices.getUserMedia({ audio: false,
        video: deviceId ? { ...size, deviceId: { exact: deviceId } } : { ...size, facingMode: "user" } });
      // camera names are only known after permission. On a Mac, Safari may pick an iPhone
      // (Continuity Camera): use the computer's own front camera unless one was chosen.
      const list = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === "videoinput");
      setCameras(list);
      const builtIn = list.find(d => /facetime|built-?in|integr|front|intern/i.test(d.label));
      if (!deviceId && builtIn && builtIn.deviceId && builtIn.deviceId !== stream.getVideoTracks()[0]?.getSettings().deviceId) {
        stream.getTracks().forEach(t => t.stop());
        stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: { ...size, deviceId: { exact: builtIn.deviceId } } });
      }
      streamRef.current = stream;
      const track = stream.getVideoTracks()[0];
      setCameraId(track?.getSettings().deviceId ?? deviceId ?? "");
      // built-in camera: mirror (your right hand on the right); security/other cameras: as filmed.
      // A choice made with the "Mirror" switch is remembered for each camera.
      const label = track?.label ?? "", saved = localStorage.getItem(`nexguard.mirror:${label}`);
      cameraLabelRef.current = label;
      mirrorRef.current = saved ? saved === "on" : autoMirror(label, track?.getSettings().facingMode);
      setMirror(mirrorRef.current);
      const v = videoRef.current!;
      v.srcObject = stream;
      await v.play();
      setSource("camera");
      await run(modelReady, true);
    } catch (err) {
      console.error(err);
      if (!(err instanceof Error && err.message === "model")) setProblem(cameraProblem(err));
      stop();
    } finally { setBusy(false); }
  };

  const startFile = async (f: File | undefined) => {
    if (!f) return;
    setProblem(""); setBusy(true);
    const modelReady = ensureModel();
    try {
      stop();
      const v = videoRef.current!;
      mirrorRef.current = false; setMirror(false);           // a video is analysed as it was filmed
      fileUrlRef.current = URL.createObjectURL(f);
      v.src = fileUrlRef.current;
      await v.play();
      setSource("file");
      await run(modelReady, false);
    } catch (err) {
      console.error(err);
      if (!(err instanceof Error && err.message === "model"))
        setProblem("This browser can't play this video. Save it as MP4 (H.264) and try again.");
      stop();
    } finally { setBusy(false); }
  };

  /* ---------- detection ---------- */
  const run = async (modelReady: Promise<Detector>, live: boolean) => {
    let detector: Detector;
    try { detector = await modelReady; } catch {
      setProblem("The AI model could not be downloaded. Check the internet connection and press the button again.");
      throw new Error("model");
    }
    if (showShapeRef.current) await shapeFinder();
    const id = ++loopIdRef.current;
    void detect(detector, id, live);
    draw(id);
  };

  /** Count every new picture the video shows. Re-requested for each source because some
   *  browsers drop the request when the source changes. */
  const watchFrames = (id: number) => {
    const v = videoRef.current as (HTMLVideoElement & { requestVideoFrameCallback?: (cb: () => void) => number; cancelVideoFrameCallback?: (h: number) => void }) | null;
    if (!v?.requestVideoFrameCallback) return;                    // the gate then analyses every pass
    if (frameCbRef.current) v.cancelVideoFrameCallback?.(frameCbRef.current);
    const onFrame = () => {
      if (id !== loopIdRef.current) return;
      gateRef.current.frame(performance.now()); framesRef.current++;
      frameCbRef.current = v.requestVideoFrameCallback!(onFrame);
    };
    frameCbRef.current = v.requestVideoFrameCallback(onFrame);
  };

  const detect = async (detector: Detector, id: number, live: boolean) => {
    const v = videoRef.current!, gate = gateRef.current;
    if (!frameRef.current) frameRef.current = document.createElement("canvas");
    const frame = frameRef.current;
    watchFrames(id);
    const runStart = live ? performance.now() / 1000 : 0;
    // requestAnimationFrame stops in a background tab; a timer keeps detection going there
    const nextTick = () => new Promise(r => (document.hidden ? setTimeout(r, 0) : requestAnimationFrame(() => r(null))));
    let count = 0, since = performance.now(), lastResult = 0, camFrames = framesRef.current;
    while (id === loopIdRef.current) {
      if (v.ended) { setProblem(""); setEntries(e => [{ id: `end-${Date.now()}`, time: localISO(new Date()), text: "Video finished.", color: "#667085" }, ...e].slice(0, 8)); break; }
      if (v.paused || v.readyState < 2 || !v.videoWidth) {
        if (live && v.paused) await v.play().catch(() => null);  // Safari pauses a camera when the page is hidden
        await sleep(50); continue;
      }
      if (!gate.ready(performance.now())) { await nextTick(); continue; }
      gate.analysed();
      const w = v.videoWidth, h = v.videoHeight;
      if (frame.width !== w || frame.height !== h) { frame.width = w; frame.height = h; }
      const fctx = frame.getContext("2d")!;
      if (mirrorRef.current) {                           // mirror view: flip left and right
        fctx.setTransform(-1, 0, 0, 1, w, 0); fctx.drawImage(v, 0, 0, w, h); fctx.setTransform(1, 0, 0, 1, 0, 0);
      } else fctx.drawImage(v, 0, 0, w, h);
      const capturedAt = performance.now() / 1000, mediaTime = v.currentTime;
      const zs = zonesRef.current, polys = zs.map(z => z.polygon.map(([x, y]) => [x * w, y * h] as [number, number]));
      let predictions;
      // the restricted zones are also analysed enlarged (YOLO), so small and distant people are found
      try { predictions = await detector.detect(frame, { focus: focusRect(polys.flat(), w, h) }); } catch (err) {
        console.error("Detection failed", err);
        setProblem("The AI stopped working. Press the button again to restart it.");
        stop(); return;
      }
      if (id !== loopIdRef.current) return;
      const resultAt = performance.now() / 1000;
      if (lastResult) intervalRef.current = 0.8 * intervalRef.current + 0.2 * (resultAt - lastResult);
      lastResult = resultAt;
      // people only (a phone box first removes a "person" that is really a phone held up);
      // weaker boxes still keep a person already followed
      const found = suppressPhonePersonFalsePositives(predictions).filter(d => kindOf(d.class) === "human");
      const seen = trackerRef.current.update(found, w, h, detector.personThreshold);
      noteMotion(seen, capturedAt, resultAt);
      const people = seen.filter(t => kindOf(stableClass(t)) === "human");
      await findShapes(people, frame);
      if (id !== loopIdRef.current) return;

      const clock = live ? capturedAt : mediaTime;
      zs.forEach((z, zi) => {                           // each zone on its own: one event per person and zone
        const state = stateIn(z.id);
        for (const t of crossingsInFrame(people, polys[zi], clock, BROWSER_CONFIG, runStart, state, z.kind ?? "area")) {
          const at = new Date(), id = eventId(at), key = `${t.id}|${z.id}`, st = state(t);
          if (followRef.current.has(key)) endStay(key, "left");          // came back after the cooldown
          const saved = report(t, z, frame, at, id, !st.outsideSeen);
          if (!server) continue;
          clipRef.current.start(id, clock, saved);
          followRef.current.set(key, { trackId: t.id, eventId: id, zone: z, entered: st.insideSince, lastInside: clock, lastSeen: clock,
            shot2: false, written: -1, saved, queue: Promise.resolve() });
          // not an event (badge, work time) or not saved: nothing to follow
          void saved.then(ok => { if (!ok && followRef.current.get(key)?.eventId === id) followRef.current.delete(key); });
        }
      });
      followStays(clock, frame);
      if (server) { clipPicture(frame, people, clock); clipRef.current.tick(clock); }
      if (zoneStatesRef.current.size && Math.random() < 0.02) {        // forget people long gone
        const alive = new Set(trackerRef.current.tracks.map(t => t.id));
        zoneStatesRef.current.forEach(m => m.forEach((_, tid) => { if (!alive.has(tid)) m.delete(tid); }));
      }

      const hold = boxHoldSeconds(intervalRef.current);
      const visible: Record<Kind, number> = { human: 0, animal: 0, vehicle: 0, object: 0 };
      for (const t of trackerRef.current.tracks) {
        const m = motionRef.current.get(t.id);
        if (m && resultAt - m.seenAt <= hold) visible[kindOf(stableClass(t))]++;
      }
      setInView(n => ((Object.keys(n) as Kind[]).every(k => n[k] === visible[k]) ? n : visible));
      count++;
      const now = performance.now();
      if (now - since >= 1000) {
        const secs = (now - since) / 1000, ai = Math.round(count / secs);   // read now: count is reset below
        setRates(r => ({ ...r, ai }));
        setRateCam(Math.round((framesRef.current - camFrames) / secs));
        count = 0; since = now; camFrames = framesRef.current;
      }
      await sleep(0);                                   // let the page draw, then the next picture
    }
  };

  const noteMotion = (seen: Track[], at: number, seenAt: number) => {
    const motion = motionRef.current;
    for (const t of seen) {
      const m = motion.get(t.id);
      if (!m) { motion.set(t.id, { box: [...t.box], at, seenAt, vx: 0, vy: 0, shown: null }); continue; }
      const dt = at - m.at;
      if (dt <= 0) continue;
      if (dt > 0.5) { m.vx = 0; m.vy = 0; } else {
        m.vx = 0.6 * m.vx + 0.4 * ((t.box[0] + t.box[2]) - (m.box[0] + m.box[2])) / 2 / dt;
        m.vy = 0.6 * m.vy + 0.4 * ((t.box[1] + t.box[3]) - (m.box[1] + m.box[3])) / 2 / dt;
      }
      m.box = [...t.box]; m.at = at; m.seenAt = seenAt;
    }
    const alive = new Set(trackerRef.current.tracks.map(t => t.id));
    for (const key of [...motion.keys()]) if (!alive.has(key)) motion.delete(key);
    for (const key of [...shapesRef.current.keys()]) if (!alive.has(key)) shapesRef.current.delete(key);
  };

  /** Body shape of each person seen in this picture (kept only while it matches the latest box). */
  const findShapes = async (people: Track[], frame: HTMLCanvasElement) => {
    const shapes = shapesRef.current, now = performance.now() / 1000;
    if (!showShapeRef.current) { shapes.clear(); return; }
    // a person without a shape yet gets one at once; otherwise wait for the next update
    if (now - shapesAtRef.current < SHAPE_EVERY_SECONDS && people.every(t => shapes.has(t.id))) return;
    shapesAtRef.current = now;
    const finder = people.length ? await shapeFinder() : null;
    let found = new Map<number, BodyShape>();
    if (finder) {
      try { found = await finder.find(frame, people.map(t => ({ id: t.id, box: t.box })), HUMAN_RGB); }
      catch (err) { console.error("Body shape failed; showing boxes only", err); shapeFinderRef.current = Promise.resolve(null); }
    }
    for (const t of people) { const s = found.get(t.id); if (s) shapes.set(t.id, s); else shapes.delete(t.id); }
  };

  /* ---------- drawing ---------- */
  const drawZone = (ctx: CanvasRenderingContext2D, z: Zone, w: number, h: number) => {
    const pts = z.polygon.map(([x, y]) => [x * w, y * h]), color = colorRef.current(z);
    if (pts.length < 3) return;
    ctx.beginPath(); pts.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y))); ctx.closePath();
    const door = z.kind === "door" && pts.length === 4;
    ctx.fillStyle = withAlpha(color, door ? 0.22 : 0.15); ctx.fill(); ctx.strokeStyle = color; ctx.lineWidth = Math.max(2, w / 320);
    if (door) {                          // a door frame: posts and top, and a thick threshold on the floor
      const [tl, tr, bl, br] = doorFrame(pts as [number, number][]);
      ctx.beginPath(); ctx.moveTo(...bl); ctx.lineTo(...tl); ctx.lineTo(...tr); ctx.lineTo(...br); ctx.lineWidth = Math.max(3, w / 200); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(...bl); ctx.lineTo(...br); ctx.lineWidth = Math.max(6, w / 90); ctx.stroke();
    } else ctx.stroke();
    // name tag at the zone's top-left corner, kept inside the picture
    const size = Math.max(13, w / 55), top = pts.reduce((a, b) => (b[1] + b[0] * 0.2 < a[1] + a[0] * 0.2 ? b : a));
    ctx.font = `bold ${size}px sans-serif`;
    const tag = z.kind === "door" ? `🚪 ${z.name}` : z.name;
    const tw = ctx.measureText(tag).width, x = Math.min(Math.max(0, top[0]), w - tw - 12), y = Math.min(Math.max(0, top[1]), h - size * 1.6);
    ctx.fillStyle = color; ctx.fillRect(x, y, tw + 12, size * 1.5);
    ctx.fillStyle = "white"; ctx.fillText(tag, x + 6, y + size * 1.1);
  };
  /** Person: body shape (filled outline) with a thin dashed box, or a thick box when there is no
   *  shape; plus a feet dot. Non-human: thinner box in its kind's colour. The shape follows the box
   *  as it glides between analyses. */
  const drawBox = (ctx: CanvasRenderingContext2D, t: Track, w: number, box: number[], shape?: BodyShape) => {
    const [x1, y1, x2, y2] = box, cls = stableClass(t), kind = kindOf(cls), color = KIND_COLOR[kind], human = kind === "human";
    const outline = human && shape && shape.fill > 0.05;
    if (outline) {
      const sx = (x2 - x1) / Math.max(1, shape.box[2] - shape.box[0]), sy = (y2 - y1) / Math.max(1, shape.box[3] - shape.box[1]);
      ctx.imageSmoothingEnabled = true;
      ctx.drawImage(shape.image, x1 + (shape.x - shape.box[0]) * sx, y1 + (shape.y - shape.box[1]) * sy, shape.side * sx, shape.side * sy);
      ctx.save(); ctx.globalAlpha = 0.6; ctx.setLineDash([Math.max(6, w / 120), Math.max(6, w / 120)]);
      ctx.strokeStyle = color; ctx.lineWidth = Math.max(1.5, w / 600); ctx.strokeRect(x1, y1, x2 - x1, y2 - y1); ctx.restore();
    } else {
      ctx.strokeStyle = color; ctx.lineWidth = human ? Math.max(3, w / 250) : Math.max(2, w / 400); ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
    }
    const score = `${Math.round((t.confs[t.confs.length - 1] ?? 0) * 100)}%`;
    let stay = -1;
    followRef.current.forEach(f => { if (f.trackId === t.id) stay = Math.max(stay, f.lastInside - f.entered); });
    const label = human ? `#${t.id} person ${score}${stay >= 1 ? ` · ⏱ ${secs(stay)}` : ""}` : `${cls} · ${KIND_LABEL[kind]} ${score}`;
    ctx.font = `bold ${Math.max(12, w / (human ? 55 : 65))}px sans-serif`;
    const tw = ctx.measureText(label).width, th = Math.max(16, w / (human ? 40 : 48)), top = y1 >= th ? y1 - th : Math.max(0, y1);
    ctx.fillStyle = color; ctx.fillRect(x1, top, tw + 10, th); ctx.fillStyle = "white"; ctx.fillText(label, x1 + 5, top + th * 0.75);
    if (!human) return;
    const [ax, ay] = anchorOf(box); ctx.beginPath(); ctx.arc(ax, ay, Math.max(4, w / 160), 0, Math.PI * 2); ctx.fillStyle = color; ctx.fill();
  };
  /** Redrawn at the screen's refresh rate: each box glides to where the model last saw the person
   *  and stays while the tracker still follows them, so it does not blink between analyses. */
  const draw = (id: number) => {
    let prev = performance.now(), since = prev, frames = 0;
    const step = (now: number) => {
      if (id !== loopIdRef.current) return;
      const v = videoRef.current, c = canvasRef.current;
      if (v && c && v.videoWidth) {
        const w = v.videoWidth, h = v.videoHeight;
        if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
        const ctx = c.getContext("2d")!; ctx.clearRect(0, 0, w, h);
        zonesRef.current.forEach(z => drawZone(ctx, z, w, h));
        const t = now / 1000, dt = Math.min(0.1, Math.max(0, now - prev) / 1000), ease = 1 - Math.exp(-dt / 0.05);
        const hold = boxHoldSeconds(intervalRef.current);
        for (const track of trackerRef.current.tracks) {
          const m = motionRef.current.get(track.id);
          if (!m || t - m.seenAt > hold) continue;
          const ahead = Math.min(MAX_AHEAD_SECONDS, t - m.at);
          const target = [m.box[0] + m.vx * ahead, m.box[1] + m.vy * ahead, m.box[2] + m.vx * ahead, m.box[3] + m.vy * ahead];
          m.shown = m.shown ? m.shown.map((x, i) => x + (target[i] - x) * ease) : target;
          drawBox(ctx, track, w, m.shown, shapesRef.current.get(track.id));
        }
      }
      prev = now; frames++;
      if (now - since >= 1000) { const view = Math.round((frames * 1000) / (now - since)); setRates(r => ({ ...r, view })); frames = 0; since = now; }
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  };

  /* ---------- time in zone and second snapshot (sent to the server while the person stays) ---------- */
  const sendStay = (f: Follow, seconds: number, state: "inside" | "left" | "stopped", snapshot = "") => {
    f.queue = f.queue.then(async () => {               // in order, and only once the event is saved
      if (!(await f.saved)) return;
      await fetch(`/api/events/${encodeURIComponent(f.eventId)}/stay`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ seconds: +Math.max(0, seconds).toFixed(1), state, snapshot }) }).catch(() => null);
    });
  };
  const endStay = (key: string, state: "left" | "stopped", snapshot = "") => {
    const f = followRef.current.get(key);
    if (!f) return;
    followRef.current.delete(key);
    const stay = f.lastInside - f.entered;
    sendStay(f, stay, state, snapshot);
    void f.saved.then(ok => ok && addEntry({ id: `${f.eventId}-stay`, time: localISO(new Date()),
      text: `Person #${f.trackId} ${state === "left" ? "left" : "was still in"} ${f.zone.name} after ${secs(stay)}`, color: "#475467" }));
  };
  function endAllStays(state: "stopped") { [...followRef.current.keys()].forEach(id => endStay(id, state)); }
  /** Each analysed picture: how long each reported person has been inside; second snapshot once. */
  const followStays = (clock: number, frame: HTMLCanvasElement) => {
    const { limit, shot } = stayCfg.current, escalateAt = limit > 0 ? limit : Infinity;
    for (const [id, f] of [...followRef.current]) {
      const z = f.zone, poly = z.polygon.map(([x, y]) => [x * frame.width, y * frame.height] as [number, number]);
      const t = trackerRef.current.tracks.find(t => t.id === f.trackId);
      if (!t || (t.missed > 0 && clock - f.lastSeen >= LOST_SECONDS)) { endStay(id, "left"); continue; }
      if (t.missed > 0) continue;
      f.lastSeen = clock;
      if (inZone(t.box, poly, z.kind ?? "area", BROWSER_CONFIG.zoneOverlap)) {
        f.lastInside = clock;
        const stay = clock - f.entered;
        let picture = "";
        if (!f.shot2 && stay >= shot) { f.shot2 = true; picture = snapshot(frame, t, z); }
        if (picture || stay - f.written >= STAY_WRITE_EVERY || (f.written < escalateAt && stay >= escalateAt)) {
          f.written = stay; sendStay(f, stay, "inside", picture);
        }
      } else if ((() => { const o = stateIn(z.id)(t).outsideSince; return o !== null && clock - o >= BROWSER_CONFIG.reentrySeconds; })()) {
        endStay(id, "left", f.shot2 ? "" : snapshot(frame, t, z));     // second picture: leaving
      }
    }
  };

  /** Evidence picture: the analysed frame (where the box was found) with the zone and the box. */
  const snapshot = (frame: HTMLCanvasElement, t: Track, z: Zone) => {
    try {
      const w = frame.width, h = frame.height, scale = Math.min(1, SNAPSHOT_MAX_WIDTH / w);
      const c = document.createElement("canvas"); c.width = Math.round(w * scale); c.height = Math.round(h * scale);
      const ctx = c.getContext("2d")!;
      ctx.setTransform(scale, 0, 0, scale, 0, 0);
      ctx.drawImage(frame, 0, 0);
      drawZone(ctx, z, w, h); drawBox(ctx, t, w, t.box, shapesRef.current.get(t.id));
      return c.toDataURL("image/jpeg", 0.8);
    } catch (err) { console.error("Snapshot failed; the event is kept without a picture", err); return ""; }
  };

  const addEntry = (e: Entry) => setEntries(prev => [e, ...prev].slice(0, 8));
  /** Sends the entry; true when the server stored it as an event (then time in zone follows). */
  const report = async (t: Track, z: Zone, frame: HTMLCanvasElement, ts: Date, id: string, appearedInside: boolean): Promise<boolean> => {
    const time = localISO(ts);
    const body = {
      id, zoneId: z.id, zoneName: z.name, trackId: t.id, category: "human" as const, detectedClass: stableClass(t),
      timestamp: time, meanConfidence: +(t.confs.reduce((a, b) => a + b, 0) / Math.max(1, t.confs.length)).toFixed(3),
      partiallyVisible: t.partial, appearedInside, snapshot: snapshot(frame, t, z),
      camera: (cameraLabelRef.current || "").replace(/\s*\([0-9a-f]{4}:[0-9a-f]{4}\)$/i, "").slice(0, 80) || "Live camera",
      // used only by a server that does not decide browser events itself (started before 1.4.0)
      recommendation: "Request Confirmation" as const, reason: "Detected in the browser; a security officer should verify.",
    };
    if (!server) {
      const reason = "Detected in the browser without the NexGuard server; a security officer should verify.";
      onLocalEvent({ ...body, reason, evidence: [], status: "pending" });
      addEntry({ id: body.id, time, text: `Person #${t.id} in ${z.name} → Request Confirmation`, color: "#1570EF" });
      return false;
    }
    const failed = (why: string) => { addEntry({ id: body.id, time, text: `Person #${t.id} in ${z.name}: NOT saved (${why})`, color: "#D92D20" }); return false; };
    for (let attempt = 1; ; attempt++) {
      let r: Response;
      try {
        r = await fetch("/api/events", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      } catch (err) {                                              // no answer at all: retry, the server may be restarting
        if (attempt < 3) { await sleep(1000 * attempt); continue; }
        console.error("Event not saved", err);
        return failed("the NexGuard server could not be reached");
      }
      if (r.status === 409) return true;                           // saved already
      if (r.status === 401) return failed("you were logged out; reload the page and log in");
      if (!r.ok) {
        const detail = await r.json().then(j => (typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail)), () => "");
        if (r.status >= 500 && attempt < 3) { await sleep(1000 * attempt); continue; }
        console.error("Event rejected", r.status, detail);
        return failed(`server answered ${r.status}${detail ? `: ${detail.slice(0, 160)}` : ""}`);
      }
      const res = await r.json().catch(() => ({}));
      if (res.reported === false) {
        addEntry({ id: body.id, time, text: `Person #${t.id} in ${z.name}: not reported (${res.reason ?? "authorized entry"})`, color: "#067647" });
        return false;
      }
      if (!res.recommendation)                                // server started before 1.4.0
        addEntry({ id: body.id, time, text: `Person #${t.id} in ${z.name} → saved as Request Confirmation. Restart the NexGuard server so it applies the zone rules.`, color: "#B54708" });
      else
        addEntry({ id: body.id, time, text: `Person #${t.id} in ${z.name} → ${res.recommendation}: ${res.reason}`, color: res.recommendation === "Escalate" ? "#D92D20" : "#1570EF" });
      return true;
    }
  };

  /* ---------- screen ---------- */
  const status = model === "loading" ? "Preparing detection…"
    : model === "error" ? "Detection could not start. Reload the page and try again."
    : model === "ready" ? `Detection ready${backend === "cpu" ? " · this browser has no graphics acceleration, so detection is slower" : ""}` : "";
  const speed = `Display ${rates.view} fps${rateCam > 0 ? ` · camera ${rateCam} fps` : ""} · ${rates.ai} analyses per second`;
  return (
    <section style={card}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 12 }}>
        <h2 style={{ fontSize: 18, fontWeight: 700, margin: 0 }}>Live camera</h2>
        {source && model === "ready"
          ? <span data-testid="fps" title={speed} style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 800, letterSpacing: ".06em",
              padding: "3px 10px", borderRadius: 999, background: source === "camera" ? "#FEE4E2" : "#EFF8FF", color: source === "camera" ? "#B42318" : "#175CD3" }}>
              <span style={{ width: 8, height: 8, borderRadius: 99, background: source === "camera" ? "#D92D20" : "#1570EF" }} />{source === "camera" ? "LIVE" : "VIDEO"}</span>
          : status && <span style={{ fontSize: 13, color: model === "error" ? "#B42318" : "#475467" }}>{model === "loading" ? "⏳ " : ""}{status}</span>}
        {source && model === "ready" && backend === "cpu" && <span style={{ fontSize: 12, color: "#B54708" }}>Slower on this browser (no graphics acceleration)</span>}
      </div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 12 }}>
        {source !== "camera"
          ? <button data-testid="start-camera" style={btn(true)} disabled={busy} onClick={() => void startCamera(cameraId || undefined)}>📷 {busy ? "Starting…" : "Use my camera"}</button>
          : <button data-testid="stop-camera" style={btn(false)} onClick={stop}>⏹ Stop camera</button>}
        {source === "file" && <button style={btn(false)} onClick={stop}>⏹ Stop video</button>}
        {server && onOpenCameras && <button data-testid="open-cameras" onClick={onOpenCameras}
          title="Cameras watched by the NexGuard computer, even when this page is closed"
          style={{ ...btn(false), display: "inline-flex", alignItems: "center", gap: 8, background: watching ? "#ECFDF3" : "#1D2939",
            color: watching ? "#067647" : "white", border: `1px solid ${watching ? "#75E0A7" : "#344054"}` }}>
          📹 Cameras
          <span style={{ width: 8, height: 8, borderRadius: 99, background: watching ? "#12B76A" : "#98A2B3",
            boxShadow: watching ? "0 0 0 3px rgba(18,183,106,.25)" : "none" }} />
          {watching > 0 && <span style={{ fontWeight: 500 }}>{watching} on</span>}</button>}
        <label style={{ ...btn(false), display: "inline-block" }}>🎞 Analyse a video
          <input data-testid="video-input" type="file" accept="video/*" hidden onChange={e => { void startFile(e.target.files?.[0]); e.target.value = ""; }} /></label>
        {cameras.length > 1 && <select aria-label="Camera" style={select} value={cameraId}
          onChange={e => { setCameraId(e.target.value); void startCamera(e.target.value); }}>
          {cameras.map((c, i) => <option key={c.deviceId || i} value={c.deviceId}>{c.label || `Camera ${i + 1}`}</option>)}
        </select>}
        <label style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 14 }} title="Outline each person's body instead of only a box">
          <input type="checkbox" data-testid="show-shape" checked={showShape} onChange={e => {
            setShowShape(e.target.checked); showShapeRef.current = e.target.checked; localStorage.setItem("nexguard.shape", e.target.checked ? "on" : "off");
            if (e.target.checked) void shapeFinder(); else shapesRef.current.clear();
          }} />
          Show body shape</label>
        {source === "camera" && <label style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 14 }}
          title="On: like a mirror (FaceTime, Photo Booth), your right hand is on the right. Off: as the camera films it, as for a security camera.">
          <input type="checkbox" data-testid="mirror" checked={mirror} onChange={e => {
            const on = e.target.checked; setMirror(on); mirrorRef.current = on;
            localStorage.setItem(`nexguard.mirror:${cameraLabelRef.current}`, on ? "on" : "off");
            endAllStays("stopped"); zoneStatesRef.current.clear(); trackerRef.current.reset(); motionRef.current.clear(); shapesRef.current.clear();   // everyone changes side
          }} />
          🪞 Mirror</label>}
        <select aria-label="Detection zone" style={select} value={usable.length > 1 && zoneId === "all" ? "all" : shown[0].id}
          onChange={e => { setZoneId(e.target.value); localStorage.setItem("nexguard.cameraZones", e.target.value); endAllStays("stopped"); zoneStatesRef.current.clear(); trackerRef.current.reset(); motionRef.current.clear(); }}>
          {usable.length > 1 && <option value="all">Zones: all {usable.length} at once</option>}
          {usable.map(z => <option key={z.id} value={z.id}>Zone: {z.name} only</option>)}
        </select>
      </div>
      <div style={{ position: "relative", background: source ? "#101828" : "radial-gradient(800px 360px at 50% 40%, #1D2939, #101828)", borderRadius: 12,
        overflow: "hidden", aspectRatio: source ? undefined : "16 / 9", minHeight: source ? undefined : 320 }}>
        <video ref={videoRef} data-testid="video" muted playsInline autoPlay
          style={{ width: "100%", display: source ? "block" : "none", transform: mirror && source === "camera" ? "scaleX(-1)" : undefined }} />
        <canvas ref={canvasRef} style={{ position: "absolute", inset: 0, width: "100%", height: "100%", pointerEvents: "none" }} />
        {!source && <div style={{ position: "absolute", inset: 0, display: "grid", placeItems: "center", alignContent: "center", gap: 14, color: "#98A2B3", textAlign: "center", padding: 20 }}>
          <div style={{ width: 84, height: 84, borderRadius: 999, display: "grid", placeItems: "center", fontSize: 38,
            background: "rgba(255,255,255,.06)", boxShadow: "inset 0 0 0 1px rgba(255,255,255,.08)" }}>📷</div>
          <div style={{ fontSize: 18, fontWeight: 650, color: "#D0D5DD" }}>Press “Use my camera” to start live detection</div>
          <div style={{ fontSize: 15 }}>People who enter a restricted zone appear in Events to Review.</div></div>}
      </div>
      {problem && <div role="alert" style={{ color: "#D92D20", marginTop: 8, fontSize: 14 }}>{problem}</div>}
      <div style={{ display: "flex", gap: 16, marginTop: 12, alignItems: "flex-start" }}>
        <div data-testid="count-human" style={{ border: "1px solid #EAECF0", borderLeft: `4px solid ${KIND_COLOR.human}`, borderRadius: 8, padding: "6px 10px", minWidth: 160 }}>
          <div style={{ fontSize: 11, fontWeight: 600, color: "#475467", textTransform: "uppercase" }}>People in view</div>
          <div style={{ fontSize: 20, fontWeight: 800 }}>{inView.human}</div>
        </div>
        <div style={{ flex: 1, fontSize: 14 }}>
          {entries.length === 0 ? <div style={{ color: "#667085" }}>No one has entered the zone yet. Zones and permitted hours are set in Settings.</div>
            : entries.map(e => <div key={e.id} data-testid="recent-event" style={{ padding: "4px 0", borderBottom: "1px solid #F2F4F7" }}>
              <span style={{ color: "#667085", marginRight: 8 }}>{hms(e.time)}</span><span style={{ color: e.color }}>{e.text}</span></div>)}
        </div>
      </div>
    </section>
  );
}
