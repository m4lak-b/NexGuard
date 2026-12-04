/**
 * 👷 Work time: a switch plus a schedule (start, end, days). While it is switched on and the clock
 * is inside the schedule, people in the zones are not reported (staff at work), except in zones set to stay watched. Same rule
 * as the server (decision_engine.work_time_active); the dashboard uses it to show the live state.
 */
export interface WorkTime { enabled: boolean; start: string; end: string; days: number[] }   // days: 0 = Monday … 6 = Sunday
export const DEFAULT_WORK_TIME: WorkTime = { enabled: false, start: "08:00", end: "18:00", days: [0, 1, 2, 3, 4, 5, 6] };
export const DAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const DAY_LONG = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

const pad = (n: number) => String(n).padStart(2, "0");
const minutes = (hhmm: string) => { const [h, m] = hhmm.split(":").map(Number); return h * 60 + m; };
const weekday = (d: Date) => (d.getDay() + 6) % 7;              // JavaScript: 0 = Sunday

/** 30/11/2026 */
export const dateText = (d: Date) => `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()}`;
/** 15:47 */
export const timeText = (d: Date) => `${pad(d.getHours())}:${pad(d.getMinutes())}`;

export function workTimeActive(now: Date, w: WorkTime): boolean {
  if (!w.enabled) return false;
  const start = minutes(w.start), end = minutes(w.end), t = now.getHours() * 60 + now.getMinutes(), day = weekday(now);
  if (start === end) return w.days.includes(day);
  if (start < end) return w.days.includes(day) && t >= start && t < end;
  if (t >= start) return w.days.includes(day);                   // overnight: evening part
  return t < end && w.days.includes((day + 6) % 7);              // after midnight: began yesterday
}

/** "08:00–18:00, Mon–Fri" */
export function scheduleText(w: WorkTime): string {
  const days = [...w.days].sort();
  const run = days.length > 1 && days.every((d, i) => i === 0 || d === days[i - 1] + 1);
  const dayText = days.length === 7 ? "every day" : run ? `${DAY_SHORT[days[0]]}–${DAY_SHORT[days[days.length - 1]]}` : days.map(d => DAY_SHORT[d]).join(", ");
  return `${w.start === w.end ? "all day" : `${w.start}–${w.end}`}, ${dayText}`;
}

/** Plain-language state: "Active now, until 18:00." / "Not active now. Next: Monday at 08:00." */
export function statusText(now: Date, w: WorkTime): string {
  if (!w.enabled) return "Switched off: people in zones are reported, also during work hours.";
  if (workTimeActive(now, w)) return w.start === w.end ? "Active now (all day)." : `Active now, until ${w.end}.`;
  for (let i = 0; i <= 7; i++) {                                 // next start
    const d = new Date(now); d.setDate(d.getDate() + i);
    const [h, m] = w.start.split(":").map(Number); d.setHours(h, m, 0, 0);
    if (d > now && w.days.includes(weekday(d)))
      return `Not active now. Next: ${i === 0 ? "today" : i === 1 ? "tomorrow" : DAY_LONG[weekday(d)]} at ${w.start}.`;
  }
  return "Not active now.";
}
