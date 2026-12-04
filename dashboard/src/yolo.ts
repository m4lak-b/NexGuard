/**
 * The browser's people detector: YOLO11n, the same AI as the security-camera detector
 * (config.json "model": "yolo11n.pt"), exported to ONNX with a 640×384 input (16:9 pictures need
 * little padding):
 *   yolo export model=yolo11n.pt format=onnx imgsz=384,640 opset=17 simplify=True
 * It runs on the graphics card through WebGPU (Safari 26+, Chrome, Edge, recent Firefox), and on
 * the processor (WebAssembly) in browsers without WebGPU: slower, but the same results. The model
 * (10 MB) and the runtime are served by NexGuard itself; nothing is downloaded from the internet.
 */
import type { Detection } from "./browserDetection";

export interface DetectOptions {
  /** [x1, y1, x2, y2] in frame pixels: also analyse this part enlarged (the restricted zones) */
  focus?: number[];
}
export interface Detector {
  detect(frame: HTMLCanvasElement, options?: DetectOptions): Promise<Detection[]>;
  /** "webgpu" (graphics card, fast) or "cpu" (processor: a few pictures a second) */
  backend: "webgpu" | "cpu";
  /** score a box needs to start following a new person */
  personThreshold: number;
}

export const YOLO_INPUT = { width: 640, height: 384 };
const NAMES = [
  "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat", "traffic light",
  "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow",
  "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
  "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove", "skateboard", "surfboard",
  "tennis racket", "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
  "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch",
  "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard",
  "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase",
  "scissors", "teddy bear", "hair drier", "toothbrush"];
const MIN_SCORE = 0.2;            // weak boxes only keep a person already followed (PERSON_THRESHOLD starts one)
const NMS_IOU = 0.7;              // Ultralytics' default, as in the Python detector
const MAX_BOXES = 100;

/** Where a frame goes in the model input: scaled to fit, centred, grey around (as Ultralytics does). */
export function letterbox(w: number, h: number, input = YOLO_INPUT) {
  const scale = Math.min(input.width / w, input.height / h);
  const nw = Math.round(w * scale), nh = Math.round(h * scale);
  return { scale, padX: (input.width - nw) / 2, padY: (input.height - nh) / 2, nw, nh };
}

/**
 * Model output [1, 4 + 80, N] (centre x, centre y, width, height in input pixels, then one score per
 * class) → boxes in frame pixels, best class per box, overlapping boxes of the same class removed.
 */
export function decodeYolo(out: ArrayLike<number>, n: number, box: ReturnType<typeof letterbox>,
                           frameW: number, frameH: number, minScore = MIN_SCORE, iouLimit = NMS_IOU): Detection[] {
  const classes = (out.length / n) - 4;
  const found: { x1: number; y1: number; x2: number; y2: number; cls: number; score: number }[] = [];
  for (let i = 0; i < n; i++) {
    let best = 0, cls = -1;
    for (let c = 0; c < classes; c++) { const s = out[(4 + c) * n + i]; if (s > best) { best = s; cls = c; } }
    if (best < minScore) continue;
    const cx = out[i], cy = out[n + i], bw = out[2 * n + i], bh = out[3 * n + i];
    const clamp = (v: number, max: number) => Math.min(max, Math.max(0, v));
    found.push({
      x1: clamp((cx - bw / 2 - box.padX) / box.scale, frameW), y1: clamp((cy - bh / 2 - box.padY) / box.scale, frameH),
      x2: clamp((cx + bw / 2 - box.padX) / box.scale, frameW), y2: clamp((cy + bh / 2 - box.padY) / box.scale, frameH),
      cls, score: best,
    });
  }
  found.sort((a, b) => b.score - a.score);
  const kept: typeof found = [];
  for (const d of found) {
    if (kept.length >= MAX_BOXES) break;
    const overlaps = kept.some(k => {
      if (k.cls !== d.cls) return false;
      const iw = Math.min(k.x2, d.x2) - Math.max(k.x1, d.x1), ih = Math.min(k.y2, d.y2) - Math.max(k.y1, d.y1);
      if (iw <= 0 || ih <= 0) return false;
      const inter = iw * ih, union = (k.x2 - k.x1) * (k.y2 - k.y1) + (d.x2 - d.x1) * (d.y2 - d.y1) - inter;
      return inter / union > iouLimit;
    });
    if (!overlaps && d.x2 - d.x1 > 1 && d.y2 - d.y1 > 1) kept.push(d);
  }
  return kept.map(d => ({ bbox: [d.x1, d.y1, d.x2 - d.x1, d.y2 - d.y1], class: NAMES[d.cls] ?? `object ${d.cls}`, score: d.score }));
}

/** A new person needs this score (weaker boxes only keep someone already followed). 0.25, as
 *  Ultralytics' default, instead of 0.35: on the demo clip it finds 92% of the people in a zone per
 *  picture instead of 85%; with 3 pictures needed for an alert, wrong "people" stayed at 0. */
export const PERSON_THRESHOLD = 0.25;
const FOCUS_MAX_SHARE = 0.45;       // a zone covering more of the picture gains little from a zoom

/** Zone zoom: the restricted zone is analysed a second time, enlarged, so small and distant people
 *  get more pixels (demo clip, people at half size: 88% found per picture instead of 74%; every
 *  person who entered was alerted). Costs a second analysis (~16 ms on an M1 Pro).
 *  Adds what the enlarged zone view found and the whole picture missed. A box from the zoom that
 *  lies mostly inside a whole-picture box of the same class is the same person (often cut by the
 *  zoom's edge) and is dropped. */
export function mergeFocus(full: Detection[], part: Detection[]): Detection[] {
  const extra = part.filter(d => {
    const [x, y, w, h] = d.bbox;
    return !full.some(f => {
      if (f.class !== d.class) return false;
      const [fx, fy, fw, fh] = f.bbox;
      const iw = Math.min(x + w, fx + fw) - Math.max(x, fx), ih = Math.min(y + h, fy + fh) - Math.max(y, fy);
      return iw > 0 && ih > 0 && (iw * ih) / Math.max(1, Math.min(w * h, fw * fh)) >= 0.5;
    });
  });
  return [...full, ...extra];
}

/** The part of the frame to enlarge for a zone, or undefined when the zone is already big. */
export function focusRect(poly: [number, number][], w: number, h: number): number[] | undefined {
  if (poly.length < 3) return undefined;
  const xs = poly.map(p => p[0]), ys = poly.map(p => p[1]);
  let x1 = Math.min(...xs), x2 = Math.max(...xs), y1 = Math.min(...ys), y2 = Math.max(...ys);
  const padX = (x2 - x1) * 0.15 + w * 0.02, padY = (y2 - y1) * 0.15 + h * 0.02;   // people at the edge
  x1 = Math.max(0, x1 - padX); y1 = Math.max(0, y1 - padY); x2 = Math.min(w, x2 + padX); y2 = Math.min(h, y2 + padY);
  if ((x2 - x1) * (y2 - y1) > FOCUS_MAX_SHARE * w * h || x2 - x1 < 16 || y2 - y1 < 16) return undefined;
  return [x1, y1, x2, y2];
}

/** true when this browser can run YOLO on the graphics card */
export async function webgpuAvailable() {
  const gpu = (navigator as Navigator & { gpu?: { requestAdapter(): Promise<unknown> } }).gpu;
  if (!gpu) return false;
  try { return !!(await gpu.requestAdapter()); } catch { return false; }
}

export async function loadYolo(): Promise<Detector> {
  const gpu = await webgpuAvailable();
  const ort = await import("onnxruntime-web/webgpu");
  ort.env.logLevel = "error";
  const url = new URL("models/yolo11n.onnx", document.baseURI).href;
  const open = (ep: "webgpu" | "wasm") => ort.InferenceSession.create(url, { executionProviders: [ep], graphOptimizationLevel: "all" });
  let backend: Detector["backend"] = gpu ? "webgpu" : "cpu";
  let session = await (gpu ? open("webgpu").catch(() => { backend = "cpu"; return open("wasm"); }) : open("wasm"));
  const { width: W, height: H } = YOLO_INPUT;
  const canvas = document.createElement("canvas"); canvas.width = W; canvas.height = H;
  const ctx = canvas.getContext("2d", { willReadFrequently: true })!;
  const input = new Float32Array(3 * W * H);
  const inputName = session.inputNames[0], outputName = session.outputNames[0];
  /** YOLO on the part [sx, sy, sw, sh] of the frame; boxes in frame pixels */
  const analyse = async (frame: HTMLCanvasElement, sx: number, sy: number, sw: number, sh: number) => {
    const box = letterbox(sw, sh);
    ctx.fillStyle = "rgb(114,114,114)"; ctx.fillRect(0, 0, W, H);
    ctx.drawImage(frame, sx, sy, sw, sh, box.padX, box.padY, box.nw, box.nh);
    const px = ctx.getImageData(0, 0, W, H).data, plane = W * H;
    for (let i = 0, j = 0; i < plane; i++, j += 4) {        // RGBA → 3 planes R, G, B in 0..1
      input[i] = px[j] / 255; input[plane + i] = px[j + 1] / 255; input[2 * plane + i] = px[j + 2] / 255;
    }
    const tensor = new ort.Tensor("float32", input, [1, 3, H, W]);
    const result = await session.run({ [inputName]: tensor });
    const out = result[outputName];
    const data = await out.getData() as Float32Array;
    const n = out.dims[2];
    tensor.dispose(); out.dispose();
    return decodeYolo(data, n, box, sw, sh).map(d => ({ ...d, bbox: [d.bbox[0] + sx, d.bbox[1] + sy, d.bbox[2], d.bbox[3]] as Detection["bbox"] }));
  };
  const detector: Detector = {
    get backend() { return backend; },
    personThreshold: PERSON_THRESHOLD,
    async detect(frame, options: DetectOptions = {}) {
      const full = await analyse(frame, 0, 0, frame.width, frame.height);
      const f = options.focus;
      if (!f) return full;
      return mergeFocus(full, await analyse(frame, f[0], f[1], f[2] - f[0], f[3] - f[1]));
    },
  };
  // one analysis now: prepares the graphics card; a browser whose WebGPU can't run the model fails
  // here, and the processor is used instead of failing in the middle of monitoring
  const blank = document.createElement("canvas"); blank.width = 1280; blank.height = 720;
  try { await detector.detect(blank); }
  catch (err) {
    if (backend === "cpu") throw err;
    console.warn("WebGPU could not run the AI; using the processor", err);
    session = await open("wasm"); backend = "cpu";
    await detector.detect(blank);
  }
  return detector;
}
