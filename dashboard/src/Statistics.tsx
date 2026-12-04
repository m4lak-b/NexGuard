/**
 * 📊 Statistics (chief of security and admins): what happened over a period, from the events the
 * dashboard already has. Key figures, entries per day (by AI recommendation), per zone, per camera
 * and per hour of the day, and how officers respond. Plus the 📄 daily report card.
 */
import type React from "react";
import { useEffect, useMemo, useState } from "react";
import type { EntryEvent, Recommendation } from "./NexGuardDetector";
import { dateText } from "./workTime";
import { tell } from "./dialogs";
import { Chip, S, Switch } from "./ui";

// validated with the dataviz palette checker in this order (red and orange never side by side)
const STACK: { rec: Recommendation; color: string; label: string }[] = [
  { rec: "Escalate", color: "#D92D20", label: "Escalate" },
  { rec: "Request Confirmation", color: "#1570EF", label: "To confirm" },
  { rec: "Notify", color: "#DC6803", label: "Notify" },
];
const BAR = "#1570EF";                          // single-series bars
const INK = "#101828", INK2 = "#475467", INK3 = "#667085", GRID = "#EAECF0";

const dayKey = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const median = (xs: number[]) => { if (!xs.length) return null; const s = [...xs].sort((a, b) => a - b), m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };
export const duration = (s: number | null) => s === null ? "–" : s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.floor(s / 60)} min ${String(Math.round(s % 60)).padStart(2, "0")} s` : `${Math.floor(s / 3600)} h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")} min`;

export interface Stats {
  days: { day: string; counts: Record<string, number>; total: number }[];
  total: number; escalations: number; waiting: number; medianResponse: number | null; agreement: number | null;
  byZone: [string, number][]; byCamera: [string, number][]; byHour: number[];
  officers: { name: string; decided: number; median: number | null; overrides: number }[];
}

/** Statistics of people's events over the last `days` days (today included). */
export function computeStats(events: EntryEvent[], days: number, now = new Date()): Stats {
  const keys = Array.from({ length: days }, (_, i) => { const d = new Date(now); d.setDate(d.getDate() - (days - 1 - i)); return dayKey(d); });
  const inRange = new Set(keys);
  const people = events.filter(e => e.category === "human" && inRange.has(e.timestamp.slice(0, 10)));
  const byDay = new Map(keys.map(k => [k, { day: k, counts: {} as Record<string, number>, total: 0 }]));
  const zone = new Map<string, number>(), camera = new Map<string, number>(), hour = Array(24).fill(0);
  const responses: number[] = [], officers = new Map<string, { decided: number; times: number[]; overrides: number }>();
  let agreed = 0, decided = 0;
  for (const e of people) {
    const d = byDay.get(e.timestamp.slice(0, 10))!;
    d.counts[e.recommendation] = (d.counts[e.recommendation] ?? 0) + 1; d.total++;
    zone.set(e.zoneName, (zone.get(e.zoneName) ?? 0) + 1);
    camera.set(e.camera || "Camera", (camera.get(e.camera || "Camera") ?? 0) + 1);
    hour[+e.timestamp.slice(11, 13) || 0]++;
    if (e.status === "resolved" && e.finalDecision) {
      decided++;
      const same = e.finalDecision === e.recommendation;
      if (same) agreed++;
      const o = officers.get(e.reviewer ?? "?") ?? { decided: 0, times: [], overrides: 0 };
      o.decided++; if (!same) o.overrides++;
      const wait = e.decidedAt ? (new Date(e.decidedAt).getTime() - new Date(e.recordedAt ?? e.timestamp).getTime()) / 1000 : NaN;
      if (Number.isFinite(wait) && wait >= 0) { responses.push(wait); o.times.push(wait); }
      officers.set(e.reviewer ?? "?", o);
    }
  }
  const sorted = (m: Map<string, number>) => [...m].sort((a, b) => b[1] - a[1]);
  return {
    days: [...byDay.values()], total: people.length,
    escalations: people.filter(e => e.recommendation === "Escalate" || e.finalDecision === "Escalate").length,
    waiting: people.filter(e => e.status !== "resolved").length,
    medianResponse: median(responses), agreement: decided ? Math.round((100 * agreed) / decided) : null,
    byZone: sorted(zone), byCamera: sorted(camera), byHour: hour,
    officers: [...officers].map(([name, o]) => ({ name, decided: o.decided, median: median(o.times), overrides: o.overrides })).sort((a, b) => b.decided - a.decided),
  };
}

/** Clean axis ticks: 0 and 2–4 round steps up to at least `max`. */
function ticks(max: number) {
  const raw = Math.max(1, max) / 4, pow = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map(m => m * pow).find(s => s >= raw)!;
  const top = Math.max(step, Math.ceil(max / step) * step);
  return Array.from({ length: Math.round(top / step) + 1 }, (_, i) => i * step);
}

function Tip({ x, y, children }: { x: number; y: number; children: React.ReactNode }) {
  return <div role="tooltip" style={{ position: "fixed", left: x + 14, top: y + 14, zIndex: 80, pointerEvents: "none", background: "#101828", color: "white",
    borderRadius: 8, padding: "8px 10px", fontSize: 12, lineHeight: 1.5, boxShadow: "0 8px 24px rgba(16,24,40,.25)", whiteSpace: "nowrap" }}>{children}</div>;
}

function Card({ title, sub, children, right }: { title: string; sub?: string; children: React.ReactNode; right?: React.ReactNode }) {
  return <section style={{ ...S.card, marginBottom: 0 }}>
    <div style={{ display: "flex", alignItems: "baseline", gap: 8, marginBottom: 14 }}>
      <h3 style={{ margin: 0, fontSize: 15, fontWeight: 750 }}>{title}</h3>
      {sub && <span style={{ fontSize: 12, color: INK3 }}>{sub}</span>}
      {right && <div style={{ marginLeft: "auto" }}>{right}</div>}
    </div>{children}</section>;
}

/** Entries per day, stacked by AI recommendation (columns, 2 px gaps, rounded tops). */
function DaysChart({ days }: { days: Stats["days"] }) {
  const [tip, setTip] = useState<{ x: number; y: number; i: number } | null>(null);
  const [table, setTable] = useState(false);
  const max = Math.max(0, ...days.map(d => d.total)), tk = ticks(max), top = tk[tk.length - 1], H = 180;
  const every = days.length <= 10 ? 1 : days.length <= 31 ? Math.ceil(days.length / 10) : Math.ceil(days.length / 12);
  const legend = <div style={{ display: "flex", gap: 14, flexWrap: "wrap", fontSize: 12, color: INK2 }}>
    {STACK.map(s => <span key={s.rec} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
      <span style={{ width: 10, height: 10, borderRadius: 3, background: s.color }} />{s.label}</span>)}
    <button type="button" onClick={() => setTable(t => !t)} style={{ border: "none", background: "none", color: "#1570EF", fontSize: 12, fontWeight: 650, cursor: "pointer", padding: 0 }}>
      {table ? "Show chart" : "Show as table"}</button></div>;
  if (table) return <div>{legend}
    <table style={{ width: "100%", borderCollapse: "collapse", marginTop: 10, fontSize: 13 }}>
      <thead><tr>{["Day", ...STACK.map(s => s.label), "Total"].map(h => <th key={h} style={{ ...S.th, padding: "6px 8px" }}>{h}</th>)}</tr></thead>
      <tbody>{[...days].reverse().map(d => <tr key={d.day}><td style={{ ...S.td, padding: "6px 8px" }}>{dateText(new Date(d.day))}</td>
        {STACK.map(s => <td key={s.rec} style={{ ...S.td, padding: "6px 8px" }}>{d.counts[s.rec] ?? 0}</td>)}<td style={{ ...S.td, padding: "6px 8px", fontWeight: 700 }}>{d.total}</td></tr>)}</tbody>
    </table></div>;
  return (
    <div>
      {legend}
      <div style={{ display: "grid", gridTemplateColumns: "32px 1fr", marginTop: 12 }}>
        <div style={{ position: "relative", height: H }}>
          {tk.map(v => <span key={v} style={{ position: "absolute", right: 6, bottom: (v / top) * H - 7, fontSize: 11, color: INK3, fontVariantNumeric: "tabular-nums" }}>{v}</span>)}
        </div>
        <div style={{ position: "relative", height: H, borderBottom: `1px solid #D0D5DD` }} onMouseLeave={() => setTip(null)}>
          {tk.slice(1).map(v => <div key={v} style={{ position: "absolute", left: 0, right: 0, bottom: (v / top) * H, borderTop: `1px solid ${GRID}` }} />)}
          <div style={{ position: "absolute", inset: 0, display: "flex", alignItems: "flex-end", gap: 2 }}>
            {days.map((d, i) => {
              const segs = STACK.filter(s => d.counts[s.rec]);
              return <div key={d.day} data-testid="day-bar" onMouseMove={e => setTip({ x: e.clientX, y: e.clientY, i })}
                style={{ flex: 1, height: "100%", display: "flex", flexDirection: "column-reverse", alignItems: "center", cursor: "default",
                  background: tip?.i === i ? "rgba(16,24,40,.04)" : "transparent" }}>
                {segs.map((s, k) => <div key={s.rec} style={{ width: "100%", maxWidth: 24, height: Math.max(2, (d.counts[s.rec] / top) * H - 2), background: s.color,
                  marginTop: 2, borderRadius: k === segs.length - 1 ? "4px 4px 0 0" : 0 }} />)}
              </div>;
            })}
          </div>
        </div>
        <div />
        <div style={{ display: "flex", gap: 2, marginTop: 6 }}>
          {days.map((d, i) => <span key={d.day} style={{ flex: 1, textAlign: "center", fontSize: 11, color: INK3, whiteSpace: "nowrap", overflow: "visible" }}>
            {i % every === 0 || i === days.length - 1 ? dateText(new Date(d.day)).slice(0, 5) : ""}</span>)}
        </div>
      </div>
      {tip && days[tip.i] && <Tip x={tip.x} y={tip.y}>
        <b>{dateText(new Date(days[tip.i].day))}</b> · {days[tip.i].total} entr{days[tip.i].total === 1 ? "y" : "ies"}
        {STACK.map(s => <div key={s.rec}><span style={{ display: "inline-block", width: 8, height: 8, borderRadius: 2, background: s.color, marginRight: 6 }} />{s.label}: {days[tip.i].counts[s.rec] ?? 0}</div>)}
      </Tip>}
    </div>
  );
}

/** Horizontal bars with the value at the tip (one series: no legend). */
function Bars({ rows, empty }: { rows: [string, number][]; empty: string }) {
  const [tip, setTip] = useState<{ x: number; y: number; i: number } | null>(null);
  if (!rows.length) return <div style={{ fontSize: 13, color: INK3 }}>{empty}</div>;
  const max = Math.max(...rows.map(r => r[1])), total = rows.reduce((a, r) => a + r[1], 0);
  return <div style={{ display: "grid", gap: 8 }} onMouseLeave={() => setTip(null)}>
    {rows.slice(0, 8).map(([name, n], i) => (
      <div key={name} onMouseMove={e => setTip({ x: e.clientX, y: e.clientY, i })} style={{ display: "grid", gridTemplateColumns: "minmax(90px, 34%) 1fr", gap: 10, alignItems: "center" }}>
        <span style={{ fontSize: 13, color: INK, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={name}>{name}</span>
        <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span style={{ height: 14, width: `${Math.max(2, (n / max) * 85)}%`, background: BAR, borderRadius: "0 4px 4px 0", opacity: tip && tip.i !== i ? 0.55 : 1 }} />
          <span style={{ fontSize: 12, color: INK2, fontVariantNumeric: "tabular-nums" }}>{n}</span>
        </span>
      </div>))}
    {rows.length > 8 && <div style={{ fontSize: 12, color: INK3 }}>+ {rows.length - 8} more</div>}
    {tip && rows[tip.i] && <Tip x={tip.x} y={tip.y}><b>{rows[tip.i][0]}</b><br />{rows[tip.i][1]} entries · {Math.round((100 * rows[tip.i][1]) / total)}% of the period</Tip>}
  </div>;
}

/** Entries per hour of the day: 24 columns. */
function Hours({ hours }: { hours: number[] }) {
  const [tip, setTip] = useState<{ x: number; y: number; i: number } | null>(null);
  const max = Math.max(1, ...hours), H = 110, peak = hours.indexOf(Math.max(...hours));
  return <div onMouseLeave={() => setTip(null)}>
    <div style={{ height: H, display: "flex", alignItems: "flex-end", gap: 2, borderBottom: "1px solid #D0D5DD" }}>
      {hours.map((n, i) => <div key={i} onMouseMove={e => setTip({ x: e.clientX, y: e.clientY, i })}
        style={{ flex: 1, height: "100%", display: "flex", alignItems: "flex-end", justifyContent: "center", background: tip?.i === i ? "rgba(16,24,40,.04)" : "transparent" }}>
        {n > 0 && <div style={{ width: "100%", maxWidth: 24, height: Math.max(2, (n / max) * (H - 18)), background: BAR, borderRadius: "4px 4px 0 0" }} />}
      </div>)}
    </div>
    <div style={{ display: "flex", gap: 2, marginTop: 4 }}>
      {hours.map((_, i) => <span key={i} style={{ flex: 1, textAlign: "center", fontSize: 10, color: INK3 }}>{i % 3 === 0 ? `${String(i).padStart(2, "0")}h` : ""}</span>)}
    </div>
    {hours.some(Boolean) && <div style={{ fontSize: 12, color: INK2, marginTop: 6 }}>Busiest: <b>{String(peak).padStart(2, "0")}:00–{String((peak + 1) % 24).padStart(2, "0")}:00</b> ({hours[peak]} entries)</div>}
    {tip && <Tip x={tip.x} y={tip.y}><b>{String(tip.i).padStart(2, "0")}:00–{String((tip.i + 1) % 24).padStart(2, "0")}:00</b><br />{hours[tip.i]} entries</Tip>}
  </div>;
}

/* ---------------------------------------------------------------- 📄 daily report */
interface ReportPreview {
  day: string; total: number; by_recommendation: Record<string, number>; resolved: number; waiting: number;
  escalations: unknown[]; cameras: { what: string }[]; schedule: { enabled: boolean; time: string }; whatsapp: boolean;
}
function ReportCard() {
  const yesterday = () => { const d = new Date(); d.setDate(d.getDate() - 1); return dayKey(d); };
  const [day, setDay] = useState(yesterday);
  const [r, setR] = useState<ReportPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [time, setTime] = useState("07:00");
  useEffect(() => {
    let alive = true;
    fetch(`/api/reports/daily?day=${day}`, { cache: "no-store" }).then(x => (x.ok ? x.json() : null)).then(d => {
      if (alive && d) { setR(d); setTime(d.schedule.time); }
    }).catch(() => null);
    return () => { alive = false; };
  }, [day]);
  const send = async () => {
    setBusy(true);
    const x = await fetch(`/api/reports/daily/send?day=${day}`, { method: "POST" }).catch(() => null);
    setBusy(false);
    if (!x?.ok) { tell("The report could not be sent. Check WhatsApp in Settings → Alerts."); return; }
    const res = (await x.json()).results as { ok: boolean }[];
    tell(`Report sent to ${res.filter(z => z.ok).length} of ${res.length} phone${res.length === 1 ? "" : "s"}.`, res.some(z => z.ok) ? "info" : "error");
  };
  const schedule = async (enabled: boolean, at = time) => {
    const x = await fetch("/api/reports/schedule", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled, time: at }) }).catch(() => null);
    if (x?.ok && r) { const s = await x.json(); setR({ ...r, schedule: s }); tell(s.enabled ? `The report of the previous day is sent on WhatsApp every day at ${s.time}.` : "The daily report is no longer sent automatically.", "info"); }
  };
  const problems = r?.cameras.filter(c => c.what === "problem").length ?? 0;
  return (
    <section data-testid="report-card" style={{ ...S.card, marginBottom: 0, background: "linear-gradient(135deg, #F5FAFF, #FFFFFF)" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <div style={{ width: 44, height: 44, borderRadius: 12, display: "grid", placeItems: "center", fontSize: 22, background: "linear-gradient(135deg, #D1E9FF, #B2DDFF)" }}>📄</div>
        <div style={{ flex: 1, minWidth: 220 }}>
          <div style={{ fontWeight: 750, fontSize: 15 }}>Daily report</div>
          <div style={{ fontSize: 13, color: INK2 }}>{r ? (r.total
            ? `${r.total} entries · ${r.by_recommendation.Escalate} escalated · ${r.resolved} decided · ${r.waiting} waiting${problems ? ` · ${problems} camera problem${problems > 1 ? "s" : ""}` : ""}`
            : `No entries${problems ? ` · ${problems} camera problem${problems > 1 ? "s" : ""}` : ""}`) : "…"}</div>
        </div>
        <input aria-label="Report day" type="date" value={day} max={dayKey(new Date())} onChange={e => e.target.value && setDay(e.target.value)} style={{ ...S.input, width: 160 }} />
        <a href={`/api/reports/daily/page?day=${day}`} target="_blank" rel="noreferrer" data-testid="open-report" style={{ ...S.btn("primary"), textDecoration: "none" }}>Open · print / PDF</a>
        <button style={S.btn("secondary")} disabled={busy || !r?.whatsapp} title={r?.whatsapp ? "" : "Connect WhatsApp in Settings → Alerts"} onClick={() => void send()}>
          💬 {busy ? "Sending…" : "Send on WhatsApp"}</button>
      </div>
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginTop: 14, paddingTop: 12, borderTop: "1px solid #EAECF0", fontSize: 14, color: "#344054", flexWrap: "wrap" }}>
        <Switch on={!!r?.schedule.enabled} disabled={!r || !r.whatsapp} onChange={() => void schedule(!r?.schedule.enabled)} label="Send the daily report automatically" testId="report-auto" />
        Send the previous day's report on WhatsApp every day at
        <input aria-label="Report time" type="time" value={time} onChange={e => setTime(e.target.value)} onBlur={() => r?.schedule.enabled && time !== r.schedule.time && void schedule(true, time)}
          style={{ ...S.input, width: 110, padding: "6px 8px" }} />
        {r && !r.whatsapp && <Chip tone="gray">WhatsApp not connected</Chip>}
      </div>
    </section>
  );
}

/* ---------------------------------------------------------------- page */
const PERIODS = [[1, "Today"], [7, "7 days"], [30, "30 days"], [90, "90 days"]] as const;

export default function StatisticsPage({ events }: { events: EntryEvent[] }) {
  const [days, setDays] = useState(30);
  const st = useMemo(() => computeStats(events, days), [events, days]);
  const tile = (label: string, value: string | number, note?: string, accent?: string) => (
    <div style={{ ...S.card, marginBottom: 0, padding: 18, borderTop: accent ? `3px solid ${accent}` : undefined }}>
      <div style={{ fontSize: 12, fontWeight: 650, color: INK3, textTransform: "uppercase", letterSpacing: ".05em" }}>{label}</div>
      <div style={{ fontSize: 28, fontWeight: 800, marginTop: 4, color: INK, fontVariantNumeric: "tabular-nums" }}>{value}</div>
      {note && <div style={{ fontSize: 12, color: INK3, marginTop: 2 }}>{note}</div>}
    </div>);
  return (
    <div data-testid="statistics" style={{ display: "grid", gap: 16 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <h2 style={{ ...S.h2, margin: 0, fontSize: 22 }}>Statistics</h2>
        <span style={{ fontSize: 13, color: INK3 }}>People entering restricted zones, and how officers responded</span>
        <div role="radiogroup" aria-label="Period" style={{ marginLeft: "auto", display: "flex", gap: 4, background: "#EAECF0", padding: 4, borderRadius: 10 }}>
          {PERIODS.map(([n, label]) => <button key={n} type="button" role="radio" aria-checked={days === n} onClick={() => setDays(n)}
            style={{ border: "none", borderRadius: 8, padding: "6px 12px", fontSize: 13, fontWeight: 650, cursor: "pointer", fontFamily: "inherit",
              background: days === n ? "white" : "transparent", color: days === n ? INK : INK2, boxShadow: days === n ? "0 1px 3px rgba(16,24,40,.12)" : "none" }}>{label}</button>)}
        </div>
      </div>

      <ReportCard />

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 16 }}>
        {tile("Entries", st.total, days === 1 ? "today" : `last ${days} days`)}
        {tile("Escalations", st.escalations, "by the AI or an officer", "#D92D20")}
        {tile("Waiting now", st.waiting, "not decided yet", st.waiting ? "#DC6803" : undefined)}
        {tile("Median response", duration(st.medianResponse), "from the event to the decision")}
        {tile("Agreed with the AI", st.agreement === null ? "–" : `${st.agreement}%`, "final decision = AI recommendation")}
      </div>

      {days > 1 && <Card title="Entries per day" sub="by AI recommendation"><DaysChart days={st.days} /></Card>}

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: 16 }}>
        <Card title="By zone"><Bars rows={st.byZone} empty="No entries in this period." /></Card>
        <Card title="By camera"><Bars rows={st.byCamera} empty="No entries in this period." /></Card>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: 16 }}>
        <Card title="By hour of the day"><Hours hours={st.byHour} /></Card>
        <Card title="Officers" sub="decisions in this period">
          {st.officers.length === 0 ? <div style={{ fontSize: 13, color: INK3 }}>No decisions in this period.</div> :
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
              <thead><tr>{["Officer", "Decided", "Median response", "Overrides"].map(h => <th key={h} style={{ ...S.th, padding: "8px 10px" }}>{h}</th>)}</tr></thead>
              <tbody>{st.officers.map(o => <tr key={o.name}>
                <td style={{ ...S.td, padding: "8px 10px", fontWeight: 650 }}>{o.name}</td>
                <td style={{ ...S.td, padding: "8px 10px" }}>{o.decided}</td>
                <td style={{ ...S.td, padding: "8px 10px" }}>{duration(o.median)}</td>
                <td style={{ ...S.td, padding: "8px 10px" }}>{o.overrides}</td></tr>)}</tbody>
            </table>}
        </Card>
      </div>
    </div>
  );
}
