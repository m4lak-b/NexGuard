/**
 * Reminders: an event still waiting for a decision `minutes` after it was recorded is reminded,
 * and again every `minutes` until someone decides (or puts it on hold).
 */
export interface Waiting { id: string; status: string; timestamp: string; recordedAt?: string | null }

/** When the event reached the server (local time, as the server writes it). */
export const recordedMs = (e: Waiting) => Date.parse(e.recordedAt || e.timestamp);

/** Events to remind now; `remindedAt` (event id → last reminder, ms) is updated. */
export function dueReminders<T extends Waiting>(events: T[], remindedAt: Map<string, number>, now: number, minutes: number): T[] {
  const limit = minutes * 60_000;
  const due = events.filter(e => {
    if (e.status !== "pending") return false;
    const at = recordedMs(e);
    if (!Number.isFinite(at) || now - at < limit) return false;
    const last = remindedAt.get(e.id);
    return last === undefined || now - last >= limit;
  });
  due.forEach(e => remindedAt.set(e.id, now));
  return due;
}

/** Short two-tone chime (browsers only allow sound after the page has been clicked once). */
export function chime() {
  try {
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    [880, 660].forEach((hz, i) => {
      const osc = ctx.createOscillator(), gain = ctx.createGain(), t = ctx.currentTime + i * 0.25;
      osc.frequency.value = hz; osc.connect(gain); gain.connect(ctx.destination);
      gain.gain.setValueAtTime(0.0001, t); gain.gain.exponentialRampToValueAtTime(0.2, t + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.22);
      osc.start(t); osc.stop(t + 0.23);
    });
    setTimeout(() => void ctx.close(), 1000);
  } catch { /* no sound: the reminder is still shown */ }
}
