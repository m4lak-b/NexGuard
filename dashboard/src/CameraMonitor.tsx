/**
 * Browser detection: test NexGuard with this computer's camera (or a video file), without the
 * Python detector. The AI (COCO-SSD) runs in the browser; when a person is in the selected zone
 * the event goes to the server, which decides the response with the same rules as the Python
 * detector. Works in Safari, Chrome, Edge and Firefox.
 */
import React, { useEffect, useRef, useState } from "react";
import type { EntryEvent, Zone } from "./NexGuardDetector";
import {
  BROWSER_CONFIG, FrameGate, Kind, MIN_SCORE, Track, Tracker, anchorOf, boxHoldSeconds, crossingsInFrame,
  kindOf, stableClass, suppressPhonePersonFalsePositives,
} from "./browserDetection";
import { Detector, ModelBase, loadCocoSsd } from "./cocoSsd";

// people are blue (the zone is red); non-human things have their own colours
const KIND_COLOR: Record<Kind, string> = { human: "#1570EF", animal: "#F79009", vehicle: "#7A5AF8", object: "#667085" };
const KIND_LABEL: Record<Kind, string> = { human: "person", animal: "animal", vehicle: "vehicle", object: "non-human" };
const SNAPSHOT_MAX_WIDTH = 1280;
const MAX_AHEAD_SECONDS = 0.1;                // boxes are moved on by the person's speed for at most this long
// used when the server has no zones (dashboard opened without the NexGuard server)
const TEST_ZONE: Zone = { id: "browser-test", name: "Test zone (left side)", polygon: [[0.02, 0.05], [0.3, 0.05], [0.3, 0.95], [0.02, 0.95]],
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
    return "The camera is busy. Close other apps that use it (FaceTime, Zoom, Teams, or the Python detector with --source 0) and try again.";
  return "The camera could not be started. Reload the page and try again.";
}

export default function CameraMonitor({ zones, server, onLocalEvent }: {
  zones: Zone[]; server: boolean; onLocalEvent: (ev: EntryEvent) => void;
}) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const frameRef = useRef<HTMLCanvasElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const fileUrlRef = useRef<string | null>(null);
  const detectorRef = useRef<{ base: ModelBase; ready: Promise<Detector> } | null>(null);
  const framesRef = useRef(0);                // pictures the camera delivered (for the camera fps)
  const trackerRef = useRef(new Tracker());
  const gateRef = useRef(new FrameGate());
  const motionRef = useRef(new Map<number, Motion>());
  const intervalRef = useRef(0.05);           // seconds between analyses (smoothed), for the box hold time
  const loopIdRef = useRef(0);
  const frameCbRef = useRef(0);

  const usable = zones.length ? zones : [TEST_ZONE];
  const [zoneId, setZoneId] = useState(() => localStorage.getItem("nexguard.cameraZone") ?? "");
  const zone = usable.find(z => z.id === zoneId) ?? usable[0];
  const zoneRef = useRef(zone); zoneRef.current = zone;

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
  const [base, setBase] = useState<ModelBase>(() => (localStorage.getItem("nexguard.model") as ModelBase) || "mobilenet_v2");
  const baseRef = useRef(base); baseRef.current = base;
  const [showObjects, setShowObjects] = useState(() => localStorage.getItem("nexguard.objects") !== "off");
  const showObjectsRef = useRef(showObjects); showObjectsRef.current = showObjects;
  const [entries, setEntries] = useState<Entry[]>([]);

  const ensureModel = () => {
    const want = baseRef.current;
    if (detectorRef.current?.base !== want) {
      setModel("loading");
      const ready = loadCocoSsd(want);
      detectorRef.current = { base: want, ready };
      ready.then(d => { if (detectorRef.current?.ready === ready) { setModel("ready"); setBackend(d.backend); } },
        err => { console.error(err); if (detectorRef.current?.ready === ready) { setModel("error"); detectorRef.current = null; } });
    }
    return detectorRef.current!.ready;
  };

  /* ---------- sources ---------- */
  const stop = () => {
    loopIdRef.current++;
    streamRef.current?.getTracks().forEach(t => t.stop());
    streamRef.current = null;
    const v = videoRef.current;
    if (v) { v.pause(); v.srcObject = null; v.removeAttribute("src"); v.load(); }
    if (fileUrlRef.current) URL.revokeObjectURL(fileUrlRef.current);
    fileUrlRef.current = null;
    trackerRef.current.reset(); gateRef.current.reset(); motionRef.current.clear();
    setSource(null); setRates({ view: 0, ai: 0 }); setRateCam(0); setInView({ human: 0, animal: 0, vehicle: 0, object: 0 });
    const c = canvasRef.current; c?.getContext("2d")?.clearRect(0, 0, c.width, c.height);
  };
  useEffect(() => () => stop(), []);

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
      setCameraId(stream.getVideoTracks()[0]?.getSettings().deviceId ?? deviceId ?? "");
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
      fileUrlRef.current = URL.createObjectURL(f);
      v.src = fileUrlRef.current;
      await v.play();
      setSource("file");
      await run(modelReady, false);
    } catch (err) {
      console.error(err);
      if (!(err instanceof Error && err.message === "model"))
        setProblem("This browser can't play this video. Save it as MP4 (H.264) and try again, or analyse it with the Python detector.");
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
      frame.getContext("2d")!.drawImage(v, 0, 0, w, h);
      const capturedAt = performance.now() / 1000, mediaTime = v.currentTime;
      let predictions;
      try { predictions = await detector.detect(frame); } catch (err) {
        console.error("Detection failed", err);
        setProblem("The AI stopped working. Press the button again to restart it.");
        stop(); return;
      }
      if (id !== loopIdRef.current) return;
      const resultAt = performance.now() / 1000;
      if (lastResult) intervalRef.current = 0.8 * intervalRef.current + 0.2 * (resultAt - lastResult);
      lastResult = resultAt;
      // people (weaker boxes still keep a person already followed) and non-human things
      const found = suppressPhonePersonFalsePositives(predictions).filter(d => {
        const kind = kindOf(d.class);
        return kind === "human" || (d.score >= MIN_SCORE[kind] && (kind !== "object" || showObjectsRef.current));
      });
      const seen = trackerRef.current.update(found, w, h, BROWSER_CONFIG.detectionConfidence);
      noteMotion(seen, capturedAt, resultAt);

      // only people create alerts (the zone rules are about human entries)
      const z = zoneRef.current, poly = z.polygon.map(([x, y]) => [x * w, y * h] as [number, number]);
      const people = seen.filter(t => kindOf(stableClass(t)) === "human");
      for (const t of crossingsInFrame(people, poly, live ? capturedAt : mediaTime, BROWSER_CONFIG, runStart))
        void report(t, z, frame);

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
  };

  /* ---------- drawing ---------- */
  const drawZone = (ctx: CanvasRenderingContext2D, z: Zone, w: number, h: number) => {
    const pts = z.polygon.map(([x, y]) => [x * w, y * h]);
    if (pts.length < 3) return;
    ctx.beginPath(); pts.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y))); ctx.closePath();
    ctx.fillStyle = "rgba(217,45,32,.15)"; ctx.fill(); ctx.strokeStyle = "#D92D20"; ctx.lineWidth = Math.max(2, w / 320); ctx.stroke();
    ctx.fillStyle = "#D92D20"; ctx.font = `bold ${Math.max(14, w / 45)}px sans-serif`;
    ctx.fillText(z.name, pts[0][0] + 6, pts[0][1] + Math.max(18, w / 35));
  };
  /** Person: thick blue box with a feet dot. Non-human: thinner box in its kind's colour. */
  const drawBox = (ctx: CanvasRenderingContext2D, t: Track, w: number, box: number[]) => {
    const [x1, y1, x2, y2] = box, cls = stableClass(t), kind = kindOf(cls), color = KIND_COLOR[kind], human = kind === "human";
    ctx.strokeStyle = color; ctx.lineWidth = human ? Math.max(3, w / 250) : Math.max(2, w / 400); ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
    const score = `${Math.round((t.confs[t.confs.length - 1] ?? 0) * 100)}%`;
    const label = human ? `#${t.id} person ${score}` : `${cls} · ${KIND_LABEL[kind]} ${score}`;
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
        drawZone(ctx, zoneRef.current, w, h);
        const t = now / 1000, dt = Math.min(0.1, Math.max(0, now - prev) / 1000), ease = 1 - Math.exp(-dt / 0.05);
        const hold = boxHoldSeconds(intervalRef.current);
        for (const track of trackerRef.current.tracks) {
          const m = motionRef.current.get(track.id);
          if (!m || t - m.seenAt > hold) continue;
          const ahead = Math.min(MAX_AHEAD_SECONDS, t - m.at);
          const target = [m.box[0] + m.vx * ahead, m.box[1] + m.vy * ahead, m.box[2] + m.vx * ahead, m.box[3] + m.vy * ahead];
          m.shown = m.shown ? m.shown.map((x, i) => x + (target[i] - x) * ease) : target;
          drawBox(ctx, track, w, m.shown);
        }
      }
      prev = now; frames++;
      if (now - since >= 1000) { const view = Math.round((frames * 1000) / (now - since)); setRates(r => ({ ...r, view })); frames = 0; since = now; }
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  };

  /** Evidence picture: the analysed frame (where the box was found) with the zone and the box. */
  const snapshot = (frame: HTMLCanvasElement, t: Track, z: Zone) => {
    try {
      const w = frame.width, h = frame.height, scale = Math.min(1, SNAPSHOT_MAX_WIDTH / w);
      const c = document.createElement("canvas"); c.width = Math.round(w * scale); c.height = Math.round(h * scale);
      const ctx = c.getContext("2d")!;
      ctx.setTransform(scale, 0, 0, scale, 0, 0);
      ctx.drawImage(frame, 0, 0);
      drawZone(ctx, z, w, h); drawBox(ctx, t, w, t.box);
      return c.toDataURL("image/jpeg", 0.8);
    } catch (err) { console.error("Snapshot failed; the event is kept without a picture", err); return ""; }
  };

  const addEntry = (e: Entry) => setEntries(prev => [e, ...prev].slice(0, 8));
  const report = async (t: Track, z: Zone, frame: HTMLCanvasElement) => {
    const ts = new Date(), time = localISO(ts);
    const body = {
      id: eventId(ts), zoneId: z.id, zoneName: z.name, trackId: t.id, category: "human" as const, detectedClass: stableClass(t),
      timestamp: time, meanConfidence: +(t.confs.reduce((a, b) => a + b, 0) / Math.max(1, t.confs.length)).toFixed(3),
      partiallyVisible: t.partial, appearedInside: !t.outsideSeen, snapshot: snapshot(frame, t, z),
      // used only by a server that does not decide browser events itself (started before 1.4.0)
      recommendation: "Request Confirmation" as const, reason: "Detected in the browser; a security officer should verify.",
    };
    if (!server) {
      const reason = "Detected in the browser without the NexGuard server; a security officer should verify.";
      onLocalEvent({ ...body, reason, evidence: [], status: "pending" });
      addEntry({ id: body.id, time, text: `Person #${t.id} in ${z.name} → Request Confirmation`, color: "#1570EF" });
      return;
    }
    const failed = (why: string) => addEntry({ id: body.id, time, text: `Person #${t.id} in ${z.name}: NOT saved (${why})`, color: "#D92D20" });
    for (let attempt = 1; ; attempt++) {
      let r: Response;
      try {
        r = await fetch("/api/events", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      } catch (err) {                                              // no answer at all: retry, the server may be restarting
        if (attempt < 3) { await sleep(1000 * attempt); continue; }
        console.error("Event not saved", err);
        return failed("the NexGuard server is not running; start it with start.sh");
      }
      if (r.status === 409) return;                                // saved already
      if (r.status === 401) return failed("you were logged out; reload the page and log in");
      if (!r.ok) {
        const detail = await r.json().then(j => (typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail)), () => "");
        if (r.status >= 500 && attempt < 3) { await sleep(1000 * attempt); continue; }
        console.error("Event rejected", r.status, detail);
        return failed(`server answered ${r.status}${detail ? `: ${detail.slice(0, 160)}` : ""}`);
      }
      const res = await r.json().catch(() => ({}));
      if (res.reported === false)
        addEntry({ id: body.id, time, text: `Person #${t.id} in ${z.name}: authorized (valid badge), nothing to review`, color: "#067647" });
      else if (!res.recommendation)                                // server started before 1.4.0
        addEntry({ id: body.id, time, text: `Person #${t.id} in ${z.name} → saved as Request Confirmation. Restart the NexGuard server so it applies the zone rules.`, color: "#B54708" });
      else
        addEntry({ id: body.id, time, text: `Person #${t.id} in ${z.name} → ${res.recommendation}: ${res.reason}`, color: res.recommendation === "Escalate" ? "#D92D20" : "#1570EF" });
      return;
    }
  };

  /* ---------- screen ---------- */
  const status = model === "loading" ? "⏳ Loading the AI model (first time: about 10 s)…"
    : model === "error" ? "🔴 The AI model could not be loaded"
    : model === "ready" ? `🟢 AI ready${backend === "cpu" ? " (no graphics acceleration: slower)" : ""}` : "";
  return (
    <section style={card}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 12 }}>
        <h2 style={{ fontSize: 18, fontWeight: 700, margin: 0 }}>Test with this computer's camera</h2>
        <span style={{ fontSize: 13, color: "#475467" }}>{status}
          {source && model === "ready" && <span data-testid="fps"> · display {rates.view} fps{rateCam > 0 && <> · camera {rateCam} fps</>} · AI {rates.ai} fps</span>}</span>
      </div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 12 }}>
        {source !== "camera"
          ? <button data-testid="start-camera" style={btn(true)} disabled={busy} onClick={() => void startCamera(cameraId || undefined)}>📷 {busy ? "Starting…" : "Use my camera"}</button>
          : <button data-testid="stop-camera" style={btn(false)} onClick={stop}>⏹ Stop camera</button>}
        {source === "file" && <button style={btn(false)} onClick={stop}>⏹ Stop video</button>}
        <label style={{ ...btn(false), display: "inline-block" }}>🎞 Test with a video file
          <input data-testid="video-input" type="file" accept="video/*" hidden onChange={e => { void startFile(e.target.files?.[0]); e.target.value = ""; }} /></label>
        {cameras.length > 1 && <select aria-label="Camera" style={select} value={cameraId}
          onChange={e => { setCameraId(e.target.value); void startCamera(e.target.value); }}>
          {cameras.map((c, i) => <option key={c.deviceId || i} value={c.deviceId}>{c.label || `Camera ${i + 1}`}</option>)}
        </select>}
        <select aria-label="AI model" style={select} value={base} title="Fast analyses up to about 60 pictures a second but misses about 1 person in 8"
          onChange={e => {
            const next = e.target.value as ModelBase; setBase(next); baseRef.current = next; localStorage.setItem("nexguard.model", next);
            if (source === "camera") void startCamera(cameraId || undefined);
          }}>
          <option value="mobilenet_v2">AI: Accurate (up to ~35 fps)</option>
          <option value="lite_mobilenet_v2">AI: Fast (up to ~60 fps)</option>
        </select>
        <label style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 14 }}>
          <input type="checkbox" checked={showObjects} onChange={e => { setShowObjects(e.target.checked); localStorage.setItem("nexguard.objects", e.target.checked ? "on" : "off"); }} />
          Show other objects</label>
        <select aria-label="Detection zone" style={select} value={zone.id}
          onChange={e => { setZoneId(e.target.value); localStorage.setItem("nexguard.cameraZone", e.target.value); trackerRef.current.reset(); motionRef.current.clear(); }}>
          {usable.map(z => <option key={z.id} value={z.id}>Zone: {z.name}</option>)}
        </select>
      </div>
      <div style={{ position: "relative", background: "#101828", borderRadius: 10, overflow: "hidden", minHeight: source ? undefined : 200 }}>
        <video ref={videoRef} data-testid="video" muted playsInline autoPlay style={{ width: "100%", display: source ? "block" : "none" }} />
        <canvas ref={canvasRef} style={{ position: "absolute", inset: 0, width: "100%", height: "100%", pointerEvents: "none" }} />
        {!source && <div style={{ position: "absolute", inset: 0, display: "grid", placeItems: "center", color: "#98A2B3", textAlign: "center", padding: 20 }}>
          Press “Use my camera”, allow the camera, then move into the red zone.<br />The AI recognises people and non-human things (animals, vehicles, objects); people in the zone create events in Events to Review.</div>}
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
