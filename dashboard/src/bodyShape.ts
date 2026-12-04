/**
 * Body shape: the outline of each detected person instead of only a box.
 *
 * MediaPipe Selfie Segmentation (330 KB, shipped in public/models, so no download) tells, for each
 * pixel of a 256×256 picture, whether it belongs to a person. It is made for one person filling
 * the picture, so it is run on a square cut around each person box: a person far away gets the
 * same detail as one close to the camera, and each person gets their own shape. All people of a
 * picture go through the model together (~3–6 ms on a laptop graphics card).
 */
import type { GraphModel, Tensor } from "@tensorflow/tfjs";

const SIZE = 256;                 // model input and mask size
const MAX_PEOPLE = 6;             // the biggest ones, to keep the AI fast in a crowd
const MARGIN = 1.15;              // square cut = 115% of the box's longer side

export interface BodyShape {
  /** silhouette picture (SIZE×SIZE), to be drawn over the square [x, y, side] of the frame */
  image: HTMLCanvasElement;
  x: number; y: number; side: number;
  /** person box when the shape was made (the shape follows the box as it glides) */
  box: number[];
  /** part of the box covered by the body, 0..1 (0 = the model found no body) */
  fill: number;
}

/** Square cut around a box [x1, y1, x2, y2], centred on it. */
export function squareAround(box: number[], margin = MARGIN) {
  const [x1, y1, x2, y2] = box, side = Math.max(x2 - x1, y2 - y1) * margin;
  return { x: (x1 + x2) / 2 - side / 2, y: (y1 + y2) / 2 - side / 2, side };
}

/**
 * Turns a person mask (probabilities, SIZE×SIZE) into RGBA pixels: the body filled lightly in
 * `rgb`, with a solid outline `thickness` pixels wide. Only pixels inside `keep` (the person box,
 * in mask pixels) are used, so a neighbour in the same square does not get this person's colour.
 * Returns the share of `keep` covered by the body.
 */
export function paintShape(mask: ArrayLike<number>, out: Uint8ClampedArray, rgb: [number, number, number],
                           keep: [number, number, number, number], thickness: number, size = SIZE): number {
  const [kx1, ky1, kx2, ky2] = keep.map(v => Math.round(v));
  const body = (x: number, y: number) =>
    x >= kx1 && x < kx2 && y >= ky1 && y < ky2 && x >= 0 && y >= 0 && x < size && y < size && mask[y * size + x] > 0.5;
  let inside = 0;
  out.fill(0);
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    if (!body(x, y)) continue;
    inside++;
    const edge = !body(x - thickness, y) || !body(x + thickness, y) || !body(x, y - thickness) || !body(x, y + thickness);
    const i = (y * size + x) * 4;
    out[i] = rgb[0]; out[i + 1] = rgb[1]; out[i + 2] = rgb[2];
    out[i + 3] = edge ? 255 : 80;
  }
  const area = Math.max(1, (Math.min(size, kx2) - Math.max(0, kx1)) * (Math.min(size, ky2) - Math.max(0, ky1)));
  return inside / area;
}

export interface ShapeFinder {
  find(frame: HTMLCanvasElement, people: { id: number; box: number[] }[], rgb: [number, number, number]): Promise<Map<number, BodyShape>>;
}

export async function loadBodyShape(): Promise<ShapeFinder> {
  const tf = await import("@tensorflow/tfjs");
  const model: GraphModel = await tf.loadGraphModel(new URL("models/selfie-segmentation/model.json", document.baseURI).href);
  const cuts: HTMLCanvasElement[] = [];
  const cutAt = (i: number) => {
    while (cuts.length <= i) { const c = document.createElement("canvas"); c.width = c.height = SIZE; cuts.push(c); }
    return cuts[i];
  };
  return {
    async find(frame, people, rgb) {
      const shapes = new Map<number, BodyShape>();
      const chosen = [...people].sort((a, b) => (b.box[2] - b.box[0]) * (b.box[3] - b.box[1]) - (a.box[2] - a.box[0]) * (a.box[3] - a.box[1]))
        .slice(0, MAX_PEOPLE);
      if (!chosen.length) return shapes;
      const squares = chosen.map(p => squareAround(p.box));
      squares.forEach((s, i) => {                 // the square may go past the frame edge: black there
        const ctx = cutAt(i).getContext("2d", { willReadFrequently: false })!, k = SIZE / s.side;
        ctx.fillStyle = "black"; ctx.fillRect(0, 0, SIZE, SIZE);
        const sx = Math.max(0, s.x), sy = Math.max(0, s.y);
        const sw = Math.min(frame.width, s.x + s.side) - sx, sh = Math.min(frame.height, s.y + s.side) - sy;
        if (sw > 1 && sh > 1) ctx.drawImage(frame, sx, sy, sw, sh, (sx - s.x) * k, (sy - s.y) * k, sw * k, sh * k);
      });
      const input = tf.tidy(() => tf.stack(chosen.map((_, i) => tf.browser.fromPixels(cutAt(i)).toFloat().div(255))));
      const raw = model.predict(input) as Tensor;
      const probs = tf.tidy(() => tf.slice(raw, [0, 0, 0, 1], [-1, -1, -1, 1]));
      input.dispose(); raw.dispose();
      const data = await probs.data();
      probs.dispose();
      chosen.forEach((p, i) => {
        const s = squares[i], k = SIZE / s.side;
        const keep: [number, number, number, number] = [(p.box[0] - s.x) * k, (p.box[1] - s.y) * k, (p.box[2] - s.x) * k, (p.box[3] - s.y) * k];
        const image = document.createElement("canvas"); image.width = image.height = SIZE;
        const ctx = image.getContext("2d")!, pixels = ctx.createImageData(SIZE, SIZE);
        // outline about 3 screen pixels wide whatever the person's size
        const thickness = Math.min(4, Math.max(1, Math.round(3 * k)));
        const fill = paintShape(data.subarray(i * SIZE * SIZE, (i + 1) * SIZE * SIZE), pixels.data, rgb, keep, thickness);
        ctx.putImageData(pixels, 0, 0);
        shapes.set(p.id, { image, x: s.x, y: s.y, side: s.side, box: [...p.box], fill });
      });
      return shapes;
    },
  };
}
