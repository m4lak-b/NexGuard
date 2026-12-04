/**
 * Event video clips: about 5 s before and 10 s after an entry, as a sequence of JPEG pictures
 * (same format as the Python detector's clips, see nexguard/clips.py):
 *   "NXCLIP1\n" + {"entry", "t": [seconds from the entry], "sizes": [bytes]} + "\n" + JPEGs
 * The browser camera records them with ClipRecorder; ClipPlayer (Review Event) plays them.
 */
const MAGIC = "NXCLIP1\n";
export const CLIP_BEFORE = 5, CLIP_AFTER = 10;

export interface ClipPicture { t: number; blob: Blob }

export function packClip(pictures: ClipPicture[], entry: number): Blob {
  const header = JSON.stringify({ entry, t: pictures.map(p => +p.t.toFixed(3)), sizes: pictures.map(p => p.blob.size) });
  return new Blob([MAGIC, header, "\n", ...pictures.map(p => p.blob)], { type: "application/octet-stream" });
}

export interface Clip { times: number[]; entry: number; urls: string[] }
/** Reads a clip; the pictures become object URLs (call `releaseClip` when done). */
export function unpackClip(buf: ArrayBuffer): Clip {
  const bytes = new Uint8Array(buf), magic = new TextEncoder().encode(MAGIC);
  if (bytes.length < magic.length || magic.some((b, i) => bytes[i] !== b)) throw new Error("not a NexGuard clip");
  const end = bytes.indexOf(10, magic.length);
  const header = JSON.parse(new TextDecoder().decode(bytes.subarray(magic.length, end))) as { entry: number; t: number[]; sizes: number[] };
  let pos = end + 1;
  const urls = header.sizes.map(n => { const u = URL.createObjectURL(new Blob([bytes.subarray(pos, pos + n)], { type: "image/jpeg" })); pos += n; return u; });
  return { times: header.t, entry: header.entry, urls };
}
export const releaseClip = (c: Clip) => c.urls.forEach(u => URL.revokeObjectURL(u));

/** Keeps the last 5 s of pictures; for each event, records 10 s more, then sends the clip. */
export class ClipRecorder {
  private ring: ClipPicture[] = [];
  private active = new Map<string, { at: number; pictures: ClipPicture[]; saved: Promise<boolean> }>();
  private last = -1e9;
  constructor(private send: (eventId: string, clip: Blob) => Promise<unknown>, private every = 1 / 8) {}
  /** true when a new picture is due (8 per second at most) */
  due(now: number) { return now - this.last >= this.every - 1e-6; }
  /** adds a picture (its JPEG may be filled in a moment later: `picture.blob = …`) */
  add(now: number, blob: Blob): ClipPicture {
    this.last = now - this.last > 2 * this.every ? now : this.last + this.every;
    const p = { t: now, blob };
    this.ring = [...this.ring.filter(q => now - q.t <= CLIP_BEFORE), p];
    this.active.forEach(rec => rec.pictures.push(p));
    return p;
  }
  /** an event starts now; `saved` says whether the server kept it (no clip otherwise) */
  start(eventId: string, now: number, saved: Promise<boolean>) {
    if (!this.active.has(eventId)) this.active.set(eventId, { at: now, pictures: this.ring.filter(q => now - q.t <= CLIP_BEFORE), saved });
  }
  tick(now: number) {
    for (const [id, rec] of [...this.active]) if (now - rec.at >= CLIP_AFTER) this.finish(id);
  }
  finishAll() { [...this.active.keys()].forEach(id => this.finish(id)); this.ring = []; }
  private finish(id: string) {
    const rec = this.active.get(id)!;
    this.active.delete(id);
    const pictures = rec.pictures.map(p => ({ t: p.t - rec.at, blob: p.blob })).filter((p, i, a) => p.blob.size > 0 && (i === 0 || p.t > a[i - 1].t));
    if (!pictures.length) return;
    const i = pictures.findIndex(p => p.t >= -1e-6), entry = i < 0 ? pictures.length : i;
    void rec.saved.then(ok => (ok ? this.send(id, packClip(pictures, entry)) : null)).catch(() => null);
  }
}
