/**
 * NexGuard – officer dashboard for the Python YOLO detector
 * ---------------------------------------------------------------------------
 * One self-contained React component:
 *   • Displays events produced by nexguard.detector (Python + YOLO).
 *   • Delivers live event alerts and supports officer review and decisions.
 *   • Officer screens: Events to Review → Review Event → Change Response →
 *     Confirmation → Decision Recorded → Decision History  (SRD FR5–FR14)
 *
 * The AI only RECOMMENDS. Every final decision is made by a human.
 *
 * Detection: the Python detector (detect.sh / detect.bat) for real cameras, or the browser
 * test on the Live Detection page (CameraMonitor.tsx), which uses this computer's camera.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import CameraMonitor from "./CameraMonitor";

/* ======================================================================== */
/* 1. TYPES & CONSTANTS                                                     */
/* ======================================================================== */
export type Category = "human" | "animal" | "vehicle";
export type Recommendation = "Ignore" | "Notify" | "Request Confirmation" | "Escalate";
export const RESPONSES: Recommendation[] = ["Ignore", "Notify", "Request Confirmation", "Escalate"];
export function overrideResponses(recommendation: Recommendation): Recommendation[] {
  return (["Ignore", "Escalate"] as Recommendation[]).filter(response => response !== recommendation);
}


export interface Zone {
  id: string;
  name: string;
  polygon: [number, number][];          // normalised 0–1 so it fits any resolution
  permittedHours: [string, string][];   // e.g. [["08:00","18:00"]]
  requiresAccessRecord: boolean;
  animalResponse: Recommendation;
}
interface ServerZone {
  id: string; name: string; polygon: [number, number][]; permitted_hours: [string, string][];
  requires_access_record: boolean; animal_response: Recommendation;
}
const runtimeZone = (zone: ServerZone): Zone => ({
  id: zone.id, name: zone.name, polygon: zone.polygon,
  permittedHours: zone.permitted_hours, requiresAccessRecord: zone.requires_access_record,
  animalResponse: zone.animal_response,
});

export type EventStatus = "pending" | "on_hold" | "resolved";
export interface EntryEvent {
  id: string; zoneId: string; zoneName: string; trackId: number;
  category: Category; detectedClass: string; timestamp: string;
  meanConfidence: number; partiallyVisible: boolean; appearedInside: boolean;
  recommendation: Recommendation; reason: string; evidence: string[];
  snapshot: string; status: EventStatus;
  finalDecision?: Recommendation; reviewer?: string; overrideReason?: string;
  secondGuard?: string; decidedAt?: string;
  accessRule?: string;   // filled by the server
  latencyMs?: number;    // detector: crossing → recommendation (NFR1)
}
interface AuditEntry {
  type: "event_created" | "decision" | "settings_changed" | "password_changed" | "events_cleared";
  timestamp: string;
  actor: string;
  event_id: string | null;
  summary: string;
  details: Record<string, unknown>;
}

/* ======================================================================== */
/* 2. DECISION ENGINE (same rules as the Python version)                    */
/* ======================================================================== */
const pad = (n: number) => String(n).padStart(2, "0");
export const toLocalISO = (d: Date) =>
  `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
export const hms = (d: Date) => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
/** Unique, readable event id, e.g. EVT-20261126-221530-a3f9c1b27e. The random part stops ids made in
 *  different browsers, or after a page reload, from colliding: the server rejects a repeated id as
 *  a duplicate, so a collision would lose a real event. */
const minutes =(hhmm: string) => { const [h, m] = hhmm.split(":").map(Number); return h * 60 + m; };

export function withinPermittedHours(ts: Date, windows: [string, string][]): boolean {
  const t = ts.getHours() * 60 + ts.getMinutes() + ts.getSeconds() / 60;
  return windows.some(([s, e]) => {
    const a = minutes(s), b = minutes(e);
    return a <= b ? t >= a && t <= b : t >= a || t <= b; // second form = crosses midnight
  });
}


/* ======================================================================== */
/* 3. TRACKING & GEOMETRY                                                   */
/* ======================================================================== */

export { pointInPolygon } from "./browserDetection";

export function isValidZonePolygon(poly: [number, number][]) {
  if (poly.length < 4 || poly.some(([x, y]) =>
    !Number.isFinite(x) || !Number.isFinite(y) || x < 0 || x > 1 || y < 0 || y > 1)) return false;
  if (new Set(poly.map(([x, y]) => `${x},${y}`)).size < 4) return false;
  const area = Math.abs(poly.reduce((sum, [x, y], i) => {
    const [nx, ny] = poly[(i + 1) % poly.length];
    return sum + x * ny - nx * y;
  }, 0)) / 2;
  if (area < 0.0001) return false;
  const orientation = (a: [number, number], b: [number, number], c: [number, number]) =>
    (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
  for (let i = 0; i < poly.length; i++) {
    const a = poly[i], b = poly[(i + 1) % poly.length];
    for (let j = i + 1; j < poly.length; j++) {
      if (j === i || j === (i + 1) % poly.length || (j + 1) % poly.length === i) continue;
      const c = poly[j], d = poly[(j + 1) % poly.length];
      const abC = orientation(a, b, c), abD = orientation(a, b, d);
      const cdA = orientation(c, d, a), cdB = orientation(c, d, b);
      if ((abC > 0) !== (abD > 0) && (cdA > 0) !== (cdB > 0)) return false;
    }
  }
  return true;
}


/* ======================================================================== */
/* 4. STYLE                                                                 */
/* ======================================================================== */
const REC_COLOR: Record<Recommendation, string> = {
  Escalate: "#D92D20", Notify: "#DC6803", "Request Confirmation": "#1570EF", Ignore: "#667085",
};
const REC_BG: Record<Recommendation, string> = {
  Escalate: "#FEE4E2", Notify: "#FEF0C7", "Request Confirmation": "#D1E9FF", Ignore: "#F2F4F7",
};
const CAT_COLOR: Record<Category, string> = { human: "#E5484D", animal: "#F5A524", vehicle: "#3E7BFA" };
const SEVERITY: Record<Recommendation, number> = { Escalate: 0, "Request Confirmation": 1, Notify: 2, Ignore: 3 };

const S = {
  page: { fontFamily: "Inter, system-ui, -apple-system, Segoe UI, sans-serif", color: "#101828", background: "#F5F7FA", minHeight: "100vh" } as React.CSSProperties,
  header: { background: "#0B1B33", color: "white", padding: "14px 24px", display: "flex", alignItems: "center", gap: 24 } as React.CSSProperties,
  nav: (active: boolean): React.CSSProperties => ({ background: active ? "rgba(255,255,255,.16)" : "transparent", color: "white", border: "none", padding: "8px 14px", borderRadius: 8, cursor: "pointer", fontSize: 14, fontWeight: 600 }),
  main: { padding: 24, maxWidth: 1200, margin: "0 auto" } as React.CSSProperties,
  card: { background: "white", borderRadius: 12, padding: 20, boxShadow: "0 1px 3px rgba(16,24,40,.1)", marginBottom: 20 } as React.CSSProperties,
  h2: { fontSize: 18, fontWeight: 700, margin: "0 0 14px" } as React.CSSProperties,
  label: { fontSize: 12, fontWeight: 600, color: "#475467", textTransform: "uppercase", letterSpacing: ".04em" } as React.CSSProperties,
  input: { padding: "8px 10px", border: "1px solid #D0D5DD", borderRadius: 8, fontSize: 14, width: "100%", boxSizing: "border-box" } as React.CSSProperties,
  btn: (kind: "primary" | "secondary" | "danger" = "primary"): React.CSSProperties => ({
    padding: "10px 18px", borderRadius: 8, fontSize: 14, fontWeight: 600, cursor: "pointer",
    border: kind === "secondary" ? "1px solid #D0D5DD" : "none",
    background: kind === "primary" ? "#1570EF" : kind === "danger" ? "#D92D20" : "white",
    color: kind === "secondary" ? "#344054" : "white",
  }),
  th: { textAlign: "left", fontSize: 12, color: "#475467", padding: "10px 12px", borderBottom: "1px solid #EAECF0", textTransform: "uppercase" } as React.CSSProperties,
  td: { padding: "12px", borderBottom: "1px solid #EAECF0", fontSize: 14, verticalAlign: "middle" } as React.CSSProperties,
};

function Badge({ rec }: { rec: Recommendation }) {
  return <span data-testid="badge" style={{ background: REC_BG[rec], color: REC_COLOR[rec], padding: "4px 10px", borderRadius: 999, fontSize: 13, fontWeight: 700, whiteSpace: "nowrap" }}>{rec}</span>;
}
function StatusPill({ s }: { s: EventStatus }) {
  const map = { pending: ["Pending review", "#B54708", "#FFFAEB"], on_hold: ["On hold – awaiting confirmation", "#175CD3", "#EFF8FF"], resolved: ["Resolved", "#067647", "#ECFDF3"] } as const;
  const [t, c, bg] = map[s];
  return <span style={{ color: c, background: bg, padding: "4px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600 }}>{t}</span>;
}
const fmt = (iso: string) => { const d = new Date(iso); return `${d.toLocaleDateString()} ${hms(d)}`; };
/** Human-readable reason from a failed API response (FastAPI sends a string or a list of problems). */
export async function errorText(r: Response): Promise<string> {
  const detail = (await r.json().catch(() => null))?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d: { msg?: string }) => d.msg ?? "invalid value").join("; ");
  return `server error ${r.status}`;
}
type Me = { username: string; role: string; demoPassword?: boolean };

/* ======================================================================== */
/* 5. DEFAULT DATA                                                          */
/* ======================================================================== */
/* ======================================================================== */
/* 6. MAIN COMPONENT                                                        */
/* ======================================================================== */
type Page = "monitor" | "events" | "review" | "change" | "confirm" | "recorded" | "history" | "audit" | "settings";

export interface NexGuardProps {
  /** true when served by the NexGuard server (python -m nexguard.server): login, shared events, audit log */
  server?: boolean;
}

export default function NexGuardDetector(props: NexGuardProps) {
  const server = !!props.server;
  const [me, setMe] = useState<Me | null>(null);
  const [authChecked, setAuthChecked] = useState(!server);
  useEffect(() => {
    if (!server) return;
    fetch("/api/me").then(r => (r.ok ? r.json() : null)).then(u => { setMe(u); setAuthChecked(true); }).catch(() => setAuthChecked(true));
  }, [server]);
  if (!authChecked) return <div style={S.page} />;
  if (server && !me) return <Login onLogin={setMe} />;
  return <Dashboard {...props} me={me} onMe={setMe}
    onLogout={async () => { await fetch("/api/logout", { method: "POST" }).catch(() => null); setMe(null); }} />;
}

function Dashboard(props: NexGuardProps & { me: Me | null; onMe: (me: Me) => void; onLogout: () => void }) {
  const server = !!props.server;
  const [page, setPage] = useState<Page>(server ? "events" : "monitor");
  const [events, setEvents] = useState<EntryEvent[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [reviewer, setReviewer] = useState(props.me?.username ?? "Officer 1");
  const [toasts, setToasts] = useState<EntryEvent[]>([]);
  const [settings, setSettings] = useState<{ retention_days: number } | null>(null);
  const [settingsError, setSettingsError] = useState("");
  const [configuredZones, setConfiguredZones] = useState<Zone[]>([]);
  const seenIds = useRef<Set<string> | null>(null);
  const loaded = useRef(!server);
  const refreshInFlight = useRef(false);
  const refreshAgain = useRef(false);

  /* ---------- server sync: push changes as they happen; poll as a fallback ---------- */
  const refresh = useCallback(async () => {
    if (refreshInFlight.current) { refreshAgain.current = true; return; }
    refreshInFlight.current = true;
    try {
      do {
        refreshAgain.current = false;
        const r = await fetch("/api/events", { cache: "no-store" });
        if (r.status === 401) { props.onLogout(); return; }
        if (r.ok) { loaded.current = true; setEvents(await r.json()); }
      } while (refreshAgain.current);
    } catch (err) {
      console.warn("Could not refresh NexGuard events", err);
    } finally {
      refreshInFlight.current = false;
    }
  }, []);
  useEffect(() => {
    if (!server) return;
    void refresh();
    const stream = new EventSource("/api/events/stream");
    stream.addEventListener("change", () => { void refresh(); });
    // EventSource reconnects automatically. This slower poll also recovers if streaming is
    // unavailable in a proxy or browser configuration, and periodically rechecks the session.
    const fallback = window.setInterval(() => { void refresh(); }, 10000);
    return () => { stream.close(); window.clearInterval(fallback); };
  }, [server, refresh]);
  const applyConfiguredZones = useCallback((serverZones: ServerZone[]) => {
    const zones = serverZones.map(runtimeZone);
    setConfiguredZones(zones);
  }, []);
  useEffect(() => {
    if (!server) return;
    let active = true;
    const loadSettings = async () => {
      try {
        const r = await fetch("/api/settings");
        if (!r.ok) throw new Error(`Could not load detection settings (${r.status}).`);
        const data = await r.json();
        if (!active) return;
        setSettings({ retention_days: data.retention_days });
        applyConfiguredZones(data.zones);
        setSettingsError("");
      } catch (err) {
        if (active) setSettingsError(err instanceof Error ? err.message : "Could not load detection settings.");
      }
    };
    void loadSettings();
    return () => { active = false; };
  }, [server, applyConfiguredZones]);

  /* ---------- Alert officers about every new human event that needs review ---------- */
  useEffect(() => {
    if (seenIds.current === null) { if (loaded.current) seenIds.current = new Set(events.map(e => e.id)); return; }
    const fresh = events.filter(e => !seenIds.current!.has(e.id));
    fresh.forEach(e => seenIds.current!.add(e.id));
    const alerts = fresh.filter(e => e.category === "human" && e.status !== "resolved" &&
      e.recommendation !== "Ignore");
    if (alerts.length) {
      setToasts(prev => [...alerts, ...prev].slice(0, 3));
      setTimeout(() => setToasts(prev => prev.filter(t => !alerts.includes(t))), 8000);
    }
  }, [events, server]);

  const [pwModal, setPwModal] = useState(false);
  const [notice, setNotice] = useState("");

  // decision-in-progress
  const [pendingDecision, setPendingDecision] = useState<{ decision: Recommendation; overrideReason?: string } | null>(null);
  const [rcModal, setRcModal] = useState(false);

  const selected = events.find(e => e.id === selectedId) ?? null;

  const updateEvent = (id: string, patch: Partial<EntryEvent>) => {
    setEvents(prev => prev.map(e => (e.id === id ? { ...e, ...patch } : e)));   // update screen at once
    if (!server) return;
    fetch(`/api/events/${encodeURIComponent(id)}/decision`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: patch.status, finalDecision: patch.finalDecision, overrideReason: patch.overrideReason, secondGuard: patch.secondGuard }),
    }).then(async r => {
      if (!r.ok) alert(`Decision not saved: ${await errorText(r)}`);
      refresh();
    }).catch(() => { alert("Decision not saved: the server could not be reached. Please try again."); refresh(); });
  };

  const record = (decision: Recommendation, extra: Partial<EntryEvent> = {}) => {
    if (!selected) return;
    updateEvent(selected.id, { status: "resolved", finalDecision: decision, reviewer, decidedAt: toLocalISO(new Date()), ...extra });
    setPendingDecision({ decision, overrideReason: extra.overrideReason });
    setPage("recorded");
  };

  /* ---------------------------- screens ---------------------------- */
  const queue = events.filter(e => {
    const eventZone = configuredZones.find(z => z.id === e.zoneId) ?? configuredZones[0];
    return e.status !== "resolved" && e.category === "human" &&
      (e.recommendation !== "Ignore" || !eventZone || !withinPermittedHours(new Date(e.timestamp), eventZone.permittedHours));
  })
    .sort((a, b) => SEVERITY[a.recommendation] - SEVERITY[b.recommendation] || b.timestamp.localeCompare(a.timestamp));
  const resolved = events.filter(e => e.status === "resolved")
    .sort((a, b) => (b.decidedAt ?? "").localeCompare(a.decidedAt ?? ""));

  return (
    <div style={S.page}>
      <header style={S.header}>
        <div style={{ fontWeight: 800, fontSize: 18 }}>🛡️ NexGuard</div>
        <nav style={{ display: "flex", gap: 6 }}>
          <button style={S.nav(page === "monitor")} onClick={() => setPage("monitor")}>Live Detection</button>
          <button style={S.nav(["events", "review", "change", "confirm", "recorded"].includes(page))} onClick={() => setPage("events")}>
            Events to Review {queue.length > 0 && <span data-testid="queue-count" style={{ background: "#D92D20", borderRadius: 999, padding: "1px 8px", marginLeft: 6 }}>{queue.length}</span>}
          </button>
          <button style={S.nav(page === "history" || page === "audit")} onClick={() => setPage("history")}>Decision History</button>
          {server && props.me?.role === "admin" && <button style={S.nav(page === "settings")} onClick={() => setPage("settings")}>Settings</button>}
        </nav>
        <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
          Signed in as
          {server ? <>
            <b data-testid="user">{props.me?.username}</b><span style={{ opacity: .7 }}>({props.me?.role})</span>
            <button style={{ ...S.nav(false), border: "1px solid rgba(255,255,255,.3)" }} onClick={() => setPwModal(true)}>Change password</button>
            <button style={{ ...S.nav(false), border: "1px solid rgba(255,255,255,.3)" }} onClick={props.onLogout}>Log out</button>
          </> : <input aria-label="Reviewer" value={reviewer} onChange={e => setReviewer(e.target.value)} style={{ ...S.input, width: 130, padding: "5px 8px" }} />}
        </div>
      </header>

      <main style={S.main}>
        {settingsError && <div role="alert" style={{ ...S.card, color: "#B42318" }}>{settingsError}</div>}
        {server && props.me?.demoPassword && (
          <div role="alert" data-testid="demo-password" style={{ ...S.card, borderLeft: "6px solid #F79009", display: "flex", alignItems: "center", gap: 16 }}>
            <div style={{ flex: 1, fontSize: 14 }}><b>You are signed in with a demo password.</b> Anyone who has read the NexGuard
              guide can log in as <b>{props.me.username}</b>. Change it before using NexGuard with real cameras.</div>
            <button style={S.btn("primary")} onClick={() => setPwModal(true)}>Change password</button>
          </div>)}
        {notice && <div role="status" style={{ ...S.card, color: "#067647", fontWeight: 600 }}>✅ {notice}</div>}
        {/* stays mounted so the camera test keeps detecting while officers review events */}
        <div style={{ display: page === "monitor" ? "block" : "none" }}>
          <CameraMonitor zones={configuredZones} server={server} onLocalEvent={ev => setEvents(prev => [ev, ...prev])} />
          <DetectorStatus />
        </div>

        {page === "events" && (
          <>
            <section style={S.card}>
              <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 14 }}>
                <h2 style={{ ...S.h2, margin: 0 }}>Events to Review</h2>
                {server && props.me?.role === "admin" && queue.length > 0 &&
                  <button data-testid="clear-review" style={{ ...S.btn("secondary"), marginLeft: "auto", color: "#B42318" }} onClick={async () => {
                    if (!window.confirm(`Delete all ${queue.length} events waiting for review, with their snapshots? ` +
                      "Events with a final decision stay in Decision History. This cannot be undone.")) return;
                    const r = await fetch("/api/admin/events/clear-review", { method: "POST" }).catch(() => null);
                    if (!r?.ok) {
                      alert(!r ? "Not cleared: the NexGuard server is not running. Start it with ./start.sh."
                        : r.status === 404 || r.status === 405 ? "Not cleared: the NexGuard server is an old version. Stop it (Ctrl+C) and run ./start.sh again."
                        : `Not cleared: ${await errorText(r)}`);
                      return;
                    }
                    const { deleted_events } = await r.json();
                    setNotice(`${deleted_events} events deleted from Events to Review.`);
                    setTimeout(() => setNotice(""), 6000);
                    void refresh();
                  }}>🗑 Clear events to review</button>}
              </div>
              {queue.length === 0 ? <p style={{ color: "#667085" }}>No events waiting. Start the Python YOLO detector with <code>detect.sh --source 0</code> (or <code>detect.bat --source 0</code> on Windows).</p> : (
                <table style={{ width: "100%", borderCollapse: "collapse" }}>
                  <thead><tr>{["Time", "Restricted zone", "Detected", "Snapshot", "AI recommendation", "Status", ""].map(h => <th key={h} style={S.th}>{h}</th>)}</tr></thead>
                  <tbody>{queue.map(e => (
                    <tr key={e.id} data-testid="queue-row" style={{ borderLeft: `4px solid ${REC_COLOR[e.recommendation]}` }}>
                      <td style={S.td}>{fmt(e.timestamp)}</td>
                      <td style={S.td}>{e.zoneName}</td>
                      <td style={S.td}><span style={{ color: CAT_COLOR[e.category], fontWeight: 700 }}>●</span> {e.category} <span style={{ color: "#667085" }}>({e.detectedClass})</span></td>
                      <td style={S.td}><SnapshotPreview src={e.snapshot} alt={`Snapshot for ${e.id}`} /></td>
                      <td style={S.td}><Badge rec={e.recommendation} /></td>
                      <td style={S.td}><StatusPill s={e.status} /></td>
                      <td style={{ ...S.td, textAlign: "right" }}>
                        <button style={{ ...S.btn("primary"), padding: "10px 20px" }} onClick={() => { setSelectedId(e.id); setPage("review"); }}>Review Event</button>
                      </td>
                    </tr>))}
                  </tbody>
                </table>)}
            </section>
            <section style={S.card}>
              <h2 style={S.h2}>Recently Resolved Events – Latest 5</h2>
              {resolved.length === 0 ? <p style={{ color: "#667085" }}>Nothing resolved yet.</p> : (
                <table style={{ width: "100%", borderCollapse: "collapse" }}>
                  <thead><tr>{["Time", "Zone", "AI recommendation", "Final decision", "Reviewer"].map(h => <th key={h} style={S.th}>{h}</th>)}</tr></thead>
                  <tbody>{resolved.slice(0, 5).map(e => (
                    <tr key={e.id}><td style={S.td}>{fmt(e.timestamp)}</td><td style={S.td}>{e.zoneName}</td>
                      <td style={S.td}><Badge rec={e.recommendation} /></td><td style={S.td}>{e.finalDecision && <Badge rec={e.finalDecision} />}</td><td style={S.td}>{e.reviewer}</td></tr>))}
                  </tbody>
                </table>)}
              <button style={{ ...S.btn("secondary"), marginTop: 12 }} onClick={() => setPage("history")}>View All History →</button>
            </section>
          </>
        )}

        {page === "review" && selected && (
          <section style={S.card}>
            <button style={{ ...S.btn("secondary"), marginBottom: 16 }} onClick={() => setPage("events")}>← Back to events</button>
            <h2 style={S.h2}>Review Event · {selected.id}</h2>
            <div style={{ display: "grid", gridTemplateColumns: "1.3fr 1fr", gap: 24 }}>
              <div>
                {selected.snapshot
                  ? <SnapshotPreview src={selected.snapshot} alt="Event footage" style={{ width: "100%", borderRadius: 10, border: "1px solid #EAECF0" }} />
                  : <div style={{ aspectRatio: "16/9", background: "#101828", color: "#98A2B3", borderRadius: 10, display: "grid", placeItems: "center" }}>Demo scenario – no footage</div>}
              </div>
              <div style={{ display: "grid", gap: 14, alignContent: "start" }}>
                <Field k="Restricted zone" v={selected.zoneName} />
                <Field k="Timestamp" v={fmt(selected.timestamp)} />
                <Field k="Detected" v={`${selected.category} (${selected.detectedClass}) · confidence ${Math.round(selected.meanConfidence * 100)}%`} />
                <Field k="Access rule" v={selected.accessRule || "See the active server detection settings."} />
                <div><div style={S.label}>Authorization information</div>
                  <ul style={{ margin: "6px 0 0", paddingLeft: 18, fontSize: 14 }}>{selected.evidence.map((x, i) => <li key={i}>{x}</li>)}</ul></div>
                <div style={{ background: REC_BG[selected.recommendation], borderRadius: 10, padding: 14 }}>
                  <div style={S.label}>AI recommendation</div>
                  <div style={{ margin: "6px 0" }}><Badge rec={selected.recommendation} /></div>
                  <div data-testid="reason" style={{ fontSize: 14 }}>{selected.reason}</div>
                </div>
                <div style={{ fontSize: 13, color: "#475467" }}>ℹ️ The AI only recommends. You make the final decision.</div>

                {selected.status === "on_hold" ? (
                  <div><div style={S.label}>Confirm a final response</div>
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 8 }}>
                      {(["Ignore", "Notify", "Escalate"] as Recommendation[]).map(r =>
                        <button key={r} style={{ ...S.btn(r === "Escalate" ? "danger" : "secondary") }}
                          onClick={() => r === "Escalate" ? (setPendingDecision({ decision: r }), setPage("confirm")) : record(r)}>{r}</button>)}
                    </div></div>
                ) : selected.status === "pending" ? (
                  <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                    <button style={S.btn("primary")} onClick={() => {
                      if (selected.recommendation === "Request Confirmation") setRcModal(true);
                      else if (selected.recommendation === "Escalate") { setPendingDecision({ decision: "Escalate" }); setPage("confirm"); }
                      else record(selected.recommendation);
                    }}>Accept recommendation</button>
                    <button style={S.btn("secondary")} onClick={() => setPage("change")}>Choose a different response</button>
                  </div>
                ) : <div>Final decision: {selected.finalDecision && <Badge rec={selected.finalDecision} />} by {selected.reviewer}</div>}
              </div>
            </div>
          </section>
        )}

        {page === "change" && selected && (
          <ChangeResponse ev={selected} onCancel={() => setPage("review")} onSubmit={(decision, reason) => {
            if (decision === "Escalate") { setPendingDecision({ decision, overrideReason: reason }); setPage("confirm"); }
            else if (decision === "Request Confirmation") {
              updateEvent(selected.id, { status: "on_hold", overrideReason: reason, reviewer });
              setPendingDecision({ decision, overrideReason: reason }); setPage("recorded");
            } else record(decision, { overrideReason: reason });
          }} />
        )}

        {page === "confirm" && selected && pendingDecision && (
          <ConfirmEscalation ev={selected} onCancel={() => setPage("review")}
            onConfirm={guard => record("Escalate", { overrideReason: pendingDecision.overrideReason, secondGuard: guard || undefined })} />
        )}

        {page === "recorded" && selected && pendingDecision && (
          <section style={{ ...S.card, maxWidth: 560, margin: "40px auto", textAlign: "center" }}>
            <div style={{ fontSize: 40 }}>✅</div>
            <h2 style={S.h2}>{selected.status === "on_hold" ? "Event kept on hold" : "Decision recorded"}</h2>
            <p data-testid="recorded-summary" style={{ fontSize: 15 }}>
              <b>{selected.category} entry · {selected.zoneName}</b> ({fmt(selected.timestamp)})<br />
              Decision: <Badge rec={pendingDecision.decision} /><br />
              {selected.status === "on_hold" ? "The event stays in the review queue until a human confirms it." : "Saved to Decision History."}<br />
              Reviewer: <b>{reviewer}</b>
            </p>
            <button style={S.btn("primary")} onClick={() => setPage("events")}>Back to events</button>
          </section>
        )}

        {page === "settings" && <Settings events={events} onSaved={(zones, retentionDays) => {
          setSettings({ retention_days: retentionDays });
          applyConfiguredZones(zones);
          setSettingsError("");
        }} />}
        {page === "history" && <History events={resolved} admin={props.me?.role === "admin"} retentionDays={settings?.retention_days} onAudit={() => setPage("audit")} />}
        {page === "audit" && props.me?.role === "admin" && <AuditLog onBack={() => setPage("history")} />}
      </main>

      {rcModal && selected && (
        <Modal>
          <h3 style={{ marginTop: 0 }}>Keep this event on hold?</h3>
          <p>This event will remain in the review queue because it requires human confirmation. Do you want to accept the AI's recommendation or override it?</p>
          <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
            <button style={S.btn("secondary")} onClick={() => { setRcModal(false); setPage("change"); }}>Override response</button>
            <button style={S.btn("primary")} onClick={() => {
              updateEvent(selected.id, { status: "on_hold", reviewer });
              setRcModal(false); setPendingDecision({ decision: "Request Confirmation" }); setPage("recorded");
            }}>OK, keep on hold</button>
          </div>
        </Modal>
      )}

      {pwModal && <ChangePassword onClose={() => setPwModal(false)} onChanged={me => {
        props.onMe(me); setPwModal(false);
        setNotice("Password changed. Your other sessions were logged out.");
        setTimeout(() => setNotice(""), 6000);
      }} />}

      <div style={{ position: "fixed", right: 20, bottom: 20, display: "grid", gap: 10, zIndex: 60 }}>
        {toasts.map(t => (
          <div key={t.id} data-testid="toast" role="alert" onClick={() => { setSelectedId(t.id); setPage("review"); setToasts(prev => prev.filter(x => x.id !== t.id)); }}
            style={{ background: "white", borderLeft: `6px solid ${REC_COLOR[t.recommendation]}`, borderRadius: 10, padding: "12px 16px", boxShadow: "0 8px 24px rgba(16,24,40,.2)", cursor: "pointer", width: 320 }}>
            <div style={{ fontWeight: 700 }}>🔔 New {t.recommendation} event</div>
            <div style={{ fontSize: 13, color: "#475467" }}>{t.category} ({t.detectedClass}) · {t.zoneName} · {hms(new Date(t.timestamp))}</div>
            <div style={{ fontSize: 12, color: "#1570EF", marginTop: 4 }}>Click to review →</div>
          </div>))}
      </div>
    </div>
  );
}

function Login({ onLogin }: { onLogin: (u: Me) => void }) {
  const [username, setU] = useState(""), [password, setP] = useState(""), [err, setErr] = useState("");
  const submit = async (e: React.FormEvent) => {
    e.preventDefault(); setErr("");
    try {
      const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username, password }) });
      if (r.ok) onLogin(await r.json());
      else setErr(r.status === 429 ? await errorText(r) : "Wrong username or password.");   // 429: locked for a few minutes
    } catch {
      setErr("The NexGuard server could not be reached.");
    }
  };
  return (
    <div style={{ ...S.page, display: "grid", placeItems: "center" }}>
      <form onSubmit={submit} style={{ ...S.card, width: 360 }}>
        <div style={{ fontWeight: 800, fontSize: 22, marginBottom: 4 }}>🛡️ NexGuard</div>
        <div style={{ color: "#475467", marginBottom: 18, fontSize: 14 }}>Authorized security staff only</div>
        <div style={S.label}>Username</div>
        <input aria-label="Username" style={{ ...S.input, margin: "4px 0 12px" }} value={username} onChange={e => setU(e.target.value)} autoFocus />
        <div style={S.label}>Password</div>
        <input aria-label="Password" type="password" style={{ ...S.input, margin: "4px 0 12px" }} value={password} onChange={e => setP(e.target.value)} />
        {err && <div style={{ color: "#D92D20", fontSize: 13, marginBottom: 10 }}>{err}</div>}
        <button type="submit" style={{ ...S.btn("primary"), width: "100%" }}>Log in</button>
      </form>
    </div>
  );
}

/* ======================================================================== */
/* 7. SUB-SCREENS                                                           */
/* ======================================================================== */
function Field({ k, v }: { k: string; v: string }) {
  return <div><div style={S.label}>{k}</div><div style={{ fontSize: 15, marginTop: 4 }}>{v}</div></div>;
}
function SnapshotPreview({ src, alt, style }: { src: string; alt: string; style?: React.CSSProperties }) {
  // a server image can fail for a moment (server restarting, slow network): try twice more
  const [failures, setFailures] = useState(0), [waiting, setWaiting] = useState(false);
  useEffect(() => { setFailures(0); setWaiting(false); }, [src]);
  useEffect(() => {
    if (!waiting) return;
    const t = window.setTimeout(() => setWaiting(false), 1500);
    return () => window.clearTimeout(t);
  }, [waiting]);
  if (!src || failures > 2) return <span style={{ color: "#667085", fontSize: 12 }}>{src ? "Snapshot unavailable" : "No snapshot"}</span>;
  if (waiting) return <span style={{ color: "#667085", fontSize: 12 }}>Loading snapshot…</span>;
  const url = failures && !src.startsWith("data:") ? `${src}?retry=${failures}` : src;
  return <img src={url} alt={alt} onError={() => { setFailures(f => f + 1); setWaiting(true); }} style={style ?? {
    display: "block", width: 88, height: 54, objectFit: "cover", borderRadius: 6, background: "#101828",
  }} />;
}
function Modal({ children }: { children: React.ReactNode }) {
  return <div style={{ position: "fixed", inset: 0, background: "rgba(16,24,40,.5)", display: "grid", placeItems: "center", zIndex: 50 }}>
    <div role="dialog" style={{ background: "white", borderRadius: 12, padding: 24, maxWidth: 480, fontSize: 15 }}>{children}</div></div>;
}

export function passwordProblem(next: string, repeat: string): string {
  if (next && next.length < 8) return "The new password needs at least 8 characters.";
  if (repeat && next !== repeat) return "The two new passwords are different.";
  return "";
}

function ChangePassword({ onClose, onChanged }: { onClose: () => void; onChanged: (me: Me) => void }) {
  const [current, setCurrent] = useState(""), [next, setNext] = useState(""), [repeat, setRepeat] = useState("");
  const [err, setErr] = useState(""), [busy, setBusy] = useState(false);
  const problem = passwordProblem(next, repeat);
  const ready = !!current && !!next && next === repeat && !problem;
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!ready) return;
    setBusy(true); setErr("");
    try {
      const r = await fetch("/api/me/password", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ currentPassword: current, newPassword: next }) });
      if (r.ok) { onChanged(await r.json()); return; }
      setErr(await errorText(r));
    } catch {
      setErr("The server could not be reached.");
    }
    setBusy(false);
  };
  const field = (label: string, value: string, set: (v: string) => void, auto: string, focus = false) => <>
    <div style={S.label}>{label}</div>
    <input aria-label={label} type="password" autoComplete={auto} autoFocus={focus} value={value}
      onChange={e => set(e.target.value)} style={{ ...S.input, margin: "4px 0 12px" }} />
  </>;
  return (
    <Modal>
      <form onSubmit={submit} style={{ width: 360 }}>
        <h3 style={{ marginTop: 0 }}>Change password</h3>
        <p style={{ fontSize: 13, color: "#475467", marginTop: 0 }}>At least 8 characters. Your other sessions will be logged out.</p>
        {field("Current password", current, setCurrent, "current-password", true)}
        {field("New password", next, setNext, "new-password")}
        {field("Repeat new password", repeat, setRepeat, "new-password")}
        {(problem || err) && <div role="alert" style={{ color: "#D92D20", fontSize: 13, marginBottom: 10 }}>{problem || err}</div>}
        <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
          <button type="button" style={S.btn("secondary")} onClick={onClose}>Cancel</button>
          <button type="submit" style={{ ...S.btn("primary"), opacity: ready && !busy ? 1 : 0.5 }} disabled={!ready || busy}>{busy ? "Saving…" : "Save new password"}</button>
        </div>
      </form>
    </Modal>
  );
}

function ChangeResponse({ ev, onCancel, onSubmit }: { ev: EntryEvent; onCancel: () => void; onSubmit: (r: Recommendation, reason: string) => void }) {
  const options = overrideResponses(ev.recommendation);
  const [choice, setChoice] = useState<Recommendation | null>(null);
  const [reason, setReason] = useState("");
  return (
    <section style={{ ...S.card, maxWidth: 640, margin: "0 auto" }}>
      <h2 style={S.h2}>Change Response</h2>
      <p style={{ fontSize: 14 }}>The AI recommended <Badge rec={ev.recommendation} />. Choose a different final response: <b>Ignore</b> or <b>Escalate</b>.</p>
      <div style={{ display: "grid", gap: 8, margin: "14px 0" }}>
        {options.map(r => (
          <label key={r} style={{ display: "flex", gap: 10, alignItems: "center", padding: 12, borderRadius: 8, cursor: "pointer", border: `2px solid ${choice === r ? REC_COLOR[r] : "#EAECF0"}` }}>
            <input type="radio" name="resp" checked={choice === r} onChange={() => setChoice(r)} /> <Badge rec={r} />
          </label>))}
      </div>
      <div style={S.label}>Reason for overriding (required)</div>
      <textarea aria-label="Override reason" value={reason} onChange={e => setReason(e.target.value)} rows={3} style={{ ...S.input, marginTop: 6 }} placeholder="e.g. Maintenance staff on the approved schedule" />
      <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", marginTop: 14 }}>
        <button style={S.btn("secondary")} onClick={onCancel}>Cancel</button>
        <button style={{ ...S.btn("primary"), opacity: choice && reason.trim() ? 1 : 0.5 }} disabled={!choice || !reason.trim()} onClick={() => choice && onSubmit(choice, reason.trim())}>Submit decision</button>
      </div>
    </section>
  );
}

function ConfirmEscalation({ ev, onCancel, onConfirm }: { ev: EntryEvent; onCancel: () => void; onConfirm: (secondGuard: string) => void }) {
  const [guard, setGuard] = useState("");
  return (
    <section style={{ ...S.card, maxWidth: 560, margin: "40px auto" }}>
      <h2 style={{ ...S.h2, color: REC_COLOR.Escalate }}>Confirm escalation</h2>
      <p style={{ fontSize: 15 }}>You are about to escalate the <b>{ev.category}</b> entry into <b>{ev.zoneName}</b> at {hms(new Date(ev.timestamp))}. NexGuard does not take any action itself – your security team will respond according to procedure.</p>
      <div style={S.label}>Second authorized guard (optional)</div>
      <input aria-label="Second guard" value={guard} onChange={e => setGuard(e.target.value)} style={{ ...S.input, margin: "6px 0 16px" }} placeholder="Name of confirming guard" />
      <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
        <button style={S.btn("secondary")} onClick={onCancel}>Cancel</button>
        <button style={S.btn("danger")} onClick={() => onConfirm(guard.trim())}>Confirm escalation</button>
      </div>
    </section>
  );
}

function History({ events, admin, retentionDays, onAudit }: { events: EntryEvent[]; admin?: boolean; retentionDays?: number; onAudit: () => void }) {
  const download = (kind: "csv" | "json") => {
    const rows = events.map(e => ({ event: e.id, zone: e.zoneName, time: e.timestamp, detected: `${e.category}/${e.detectedClass}`, ai_recommendation: e.recommendation, final_decision: e.finalDecision ?? "", reviewer: e.reviewer ?? "", second_guard: e.secondGuard ?? "", override_reason: e.overrideReason ?? "", decided_at: e.decidedAt ?? "" }));
    const body = kind === "json" ? JSON.stringify(rows, null, 2)
      : [Object.keys(rows[0] ?? { event: "" }).join(","), ...rows.map(r => Object.values(r).map(v => `"${String(v).replace(/"/g, '""')}"`).join(","))].join("\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([body], { type: kind === "json" ? "application/json" : "text/csv" }));
    a.download = `nexguard_decision_history.${kind}`; a.click();
  };
  return (
    <section style={S.card}>
      <div style={{ display: "flex", alignItems: "center" }}>
        <h2 style={{ ...S.h2, margin: 0 }}>Decision History – all reviewed events</h2>
        <div style={{ marginLeft: "auto", display: "flex", gap: 8 }}>
          <button style={S.btn("secondary")} disabled={!events.length} onClick={() => download("csv")}>Export CSV</button>
          <button style={S.btn("secondary")} disabled={!events.length} onClick={() => download("json")}>Export JSON</button>
          {admin && <button style={S.btn("secondary")} onClick={onAudit}>Full audit log</button>}
        </div>
      </div>
      {retentionDays !== undefined && <p style={{ fontSize: 13, color: "#667085", margin: "8px 0 0" }}>Records and footage are kept for {retentionDays} days, then deleted automatically.</p>}
      {events.length === 0 ? <p style={{ color: "#667085" }}>No decisions recorded yet.</p> : (
        <table style={{ width: "100%", borderCollapse: "collapse", marginTop: 14 }}>
          <thead><tr>{["Event", "Location", "Date & time", "AI recommendation", "Final decision", "Reviewer", "Override reason"].map(h => <th key={h} style={S.th}>{h}</th>)}</tr></thead>
          <tbody>{events.map(e => (
            <tr key={e.id} data-testid="history-row">
              <td style={S.td}>{e.id}<div style={{ fontSize: 12, color: "#667085" }}>{e.category} ({e.detectedClass})</div></td>
              <td style={S.td}>{e.zoneName}</td><td style={S.td}>{fmt(e.timestamp)}</td>
              <td style={S.td}><Badge rec={e.recommendation} /></td>
              <td style={S.td}>{e.finalDecision && <Badge rec={e.finalDecision} />}</td>
              <td style={S.td}>{e.reviewer}{e.secondGuard && <div style={{ fontSize: 12, color: "#667085" }}>+ {e.secondGuard}</div>}</td>
              <td style={S.td}>{e.overrideReason ?? "—"}</td>
            </tr>))}
          </tbody>
        </table>)}
    </section>
  );
}

function AuditLog({ onBack }: { onBack: () => void }) {
  const [entries, setEntries] = useState<AuditEntry[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/audit", { signal: controller.signal }).then(async r => {
      if (!r.ok) throw new Error(`Could not load the audit log (${r.status}).`);
      setEntries(await r.json());
    }).catch(err => {
      if (err.name !== "AbortError") setError(err instanceof Error ? err.message : "Could not load the audit log.");
    });
    return () => controller.abort();
  }, []);
  return (
    <section style={S.card}>
      <button style={{ ...S.btn("secondary"), marginBottom: 16 }} onClick={onBack}>← Decision History</button>
      <h2 style={S.h2}>Full audit log</h2>
      {error && <div role="alert" style={{ color: "#B42318" }}>{error}</div>}
      {!entries && !error ? <p>Loading audit log…</p> : entries?.length === 0 ? <p>No audit records yet.</p> : entries && (
        <table style={{ width: "100%", borderCollapse: "collapse" }}>
          <thead><tr>{["Time", "Activity", "Actor", "Event", "Details"].map(h => <th key={h} style={S.th}>{h}</th>)}</tr></thead>
          <tbody>{entries.map((entry, i) => (
            <tr key={`${entry.type}-${entry.timestamp}-${entry.event_id ?? ""}-${i}`}>
              <td style={S.td}>{entry.timestamp ? fmt(entry.timestamp) : "—"}</td>
              <td style={S.td}>{entry.type.replace(/_/g, " ")}</td>
              <td style={S.td}>{entry.actor || "—"}</td>
              <td style={S.td}>{entry.event_id ?? "—"}</td>
              <td style={S.td}>
                {entry.summary}
                <details style={{ marginTop: 4 }}>
                  <summary style={{ cursor: "pointer", color: "#475467", fontSize: 12 }}>More details</summary>
                  <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontSize: 12 }}>{JSON.stringify(entry.details, null, 2)}</pre>
                </details>
              </td>
            </tr>
          ))}</tbody>
        </table>
      )}
    </section>
  );
}

function DetectorStatus() {
  return <section style={S.card}>
    <h2 style={S.h2}>Python YOLO detector (real cameras)</h2>
    <p style={{ color: "#475467", lineHeight: 1.55 }}>
      For cameras that run unattended, use the Python detector: it uses the stronger YOLO model and
      keeps running without a browser. Its events appear here live, like those of the camera test above.
    </p>
    <div style={{ background: "#F2F4F7", borderRadius: 8, padding: 14, fontFamily: "monospace", fontSize: 13 }}>
      <div>Mac/Linux: ./detect.sh --source 0 --show</div>
      <div>Windows:   detect.bat --source 0 --show</div>
      <div style={{ marginTop: 8, fontFamily: "inherit", color: "#475467" }}>Use your webcam as source 0. The video window is your live demo reference; replace 0 with a video file, RTSP URL, or live stream URL when needed.</div>
    </div>
    <p style={{ color: "#667085", fontSize: 13, marginBottom: 0 }}>
      Keep this page open to receive new event notifications. One tracked person in the same zone creates only one alert for five minutes; configure zones and permitted hours from Settings.
    </p>
  </section>;
}

/* ======================================================================== */
/* 9. ADMIN SETTINGS (FR1): zones, hours, rules, retention                  */
/* ======================================================================== */
const slug = (t: string) => t.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "zone";

function Settings({ events, onSaved }: { events: EntryEvent[]; onSaved: (zones: ServerZone[], retentionDays: number) => void }) {
  const [zones, setZones] = useState<ServerZone[] | null>(null);
  const [retention, setRetention] = useState(30);
  const [history, setHistory] = useState<{ changed_by: string; changed_at: string }[]>([]);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [loadError, setLoadError] = useState("");
  const load = async () => {
    setLoadError("");
    try {
      const r = await fetch("/api/admin/settings");
      if (!r.ok) throw new Error(`Could not load settings (${r.status}).`);
      const d = await r.json();
      setZones(d.zones); setRetention(d.retention_days);
      const h = await fetch("/api/admin/settings/history");
      if (!h.ok) throw new Error(`Could not load the settings change log (${h.status}).`);
      setHistory(await h.json());
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Could not load settings.");
    }
  };
  useEffect(() => { void load(); }, []);
  if (!zones) return <section style={S.card}>{loadError ? <>
    <div role="alert" style={{ color: "#B42318" }}>{loadError}</div>
    <button style={{ ...S.btn("secondary"), marginTop: 12 }} onClick={() => void load()}>Retry</button>
  </> : "Loading settings…"}</section>;

  const update = (i: number, patch: Partial<ServerZone>) => setZones(zones.map((z, j) => (j === i ? { ...z, ...patch } : z)));
  const save = async () => {
    setMsg(null);
    try {
      const r = await fetch("/api/admin/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ zones, retention_days: retention }) });
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        const detail = Array.isArray(d.detail) ? d.detail.map((e: { msg: string }) => e.msg).join("; ") : d.detail;
        throw new Error(`Not saved: ${detail ?? r.status}`);
      }
      const saved = await r.json();
      onSaved(saved.zones, saved.retention_days);
      setMsg({ ok: true, text: "Saved. The running detector now uses the updated zones." });
      await load();
    } catch (err) {
      setMsg({ ok: false, text: err instanceof Error ? err.message : "Not saved: unexpected error." });
    }
  };
  return (
    <>
      <section style={S.card}>
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <h2 style={{ ...S.h2, margin: 0 }}>Detection settings</h2>
          <span style={{ fontSize: 12, color: "#667085" }}>Admin only · changes are audited</span>
          <button style={{ ...S.btn("primary"), marginLeft: "auto" }} onClick={save} data-testid="save-settings">Save changes</button>
        </div>
        <p style={{ fontSize: 14, color: "#475467", marginBottom: 0 }}>
          These settings control Live Detection. Set each restricted doorway/floor area, permitted hours, and whether a valid access record is required. Changes take effect after saving.
        </p>
        {msg && <div role="status" style={{ marginTop: 12, padding: 10, borderRadius: 8, background: msg.ok ? "#ECFDF3" : "#FEE4E2", color: msg.ok ? "#067647" : "#B42318", fontSize: 14 }}>{msg.text}</div>}
        {loadError && <div role="alert" style={{ marginTop: 12, color: "#B42318" }}>{loadError}</div>}
      </section>

      {zones.map((z, i) => (
        <ZoneEditor key={i} zone={z} onChange={patch => update(i, patch)}
          onRemove={zones.length > 1 ? () => setZones(zones.filter((_, j) => j !== i)) : undefined}
          snapshotUrl={events.find(e => e.zoneId === z.id && e.snapshot)?.snapshot} />
      ))}
      <button style={{ ...S.btn("secondary"), marginBottom: 20 }} onClick={() => setZones([...zones, {
        id: `zone-${zones.length + 1}`, name: `New zone ${zones.length + 1}`, polygon: [[0.3, 0.5], [0.7, 0.5], [0.7, 0.95], [0.3, 0.95]],
        permitted_hours: [["08:00", "18:00"]], requires_access_record: true, animal_response: "Notify" }])}>+ Add restricted zone</button>

      <section style={S.card}>
        <h2 style={S.h2}>Automatic data cleanup</h2>
        <label style={{ fontSize: 14 }}>Keep event records, decisions, and snapshots for{" "}
          <input aria-label="Retention days" type="number" min={1} max={3650} value={retention} onChange={e => setRetention(Number(e.target.value))} style={{ ...S.input, width: 90, display: "inline-block" }} /> days before automatic deletion.</label>
      </section>

      <section style={S.card}>
        <h2 style={S.h2}>Change log</h2>
        {history.length === 0 ? <p style={{ color: "#667085", margin: 0 }}>No changes yet.</p> :
          <ul style={{ margin: 0, paddingLeft: 18, fontSize: 14 }}>{history.slice(0, 10).map((h, i) => <li key={i}>{fmt(h.changed_at)} – changed by <b>{h.changed_by}</b></li>)}</ul>}
      </section>
    </>
  );
}

function ZoneEditor({ zone, onChange, onRemove, snapshotUrl }: { zone: ServerZone; onChange: (p: Partial<ServerZone>) => void; onRemove?: () => void; snapshotUrl?: string }) {
  const [drawing, setDrawing] = useState<[number, number][] | null>(null);
  const [image, setImage] = useState<string | undefined>(snapshotUrl);
  useEffect(() => { if (!image && snapshotUrl) setImage(snapshotUrl); }, [snapshotUrl]);
  const pts = drawing ?? zone.polygon;
  const click = (e: React.MouseEvent<SVGSVGElement>) => {
    if (!drawing) return;
    const r = e.currentTarget.getBoundingClientRect();
    setDrawing([...drawing, [+((e.clientX - r.left) / r.width).toFixed(4), +((e.clientY - r.top) / r.height).toFixed(4)]]);
  };
  const [from, to] = zone.permitted_hours[0] ?? ["08:00", "18:00"];
  return (
    <section style={S.card} data-testid="zone-editor">
      <h3 style={{ margin: "0 0 8px", fontSize: 16 }}>Restricted zone · {zone.name}</h3>
      <p style={{ fontSize: 13, color: "#475467", marginTop: 0 }}>Draw at least four corners around the visible floor/door area. This is a 2D camera zone, not a 3D volume.</p>
      <div style={{ display: "grid", gridTemplateColumns: "1.3fr 1fr", gap: 24 }}>
        <div>
          <div style={{ position: "relative", background: "#101828", borderRadius: 10, overflow: "hidden", aspectRatio: image ? undefined : "16/9" }}>
            {image && <img src={image} alt="Camera view" style={{ width: "100%", display: "block" }} />}
            <svg viewBox="0 0 1 1" preserveAspectRatio="none" onClick={click} data-testid="zone-canvas"
              style={{ position: "absolute", inset: 0, width: "100%", height: "100%", cursor: drawing ? "crosshair" : "default" }}>
              {pts.length > 1 && <polygon points={pts.map(p => p.join(",")).join(" ")} fill="rgba(217,45,32,.2)" stroke="#D92D20" strokeWidth={0.004} />}
              {pts.map(([x, y], i) => <circle key={i} cx={x} cy={y} r={0.008} fill="#D92D20" />)}
            </svg>
            {!image && <div style={{ position: "absolute", left: 12, bottom: 10, color: "#98A2B3", fontSize: 12 }}>Load a camera frame to draw on it</div>}
          </div>
          <div style={{ display: "flex", gap: 8, marginTop: 10, flexWrap: "wrap" }}>
            <label style={{ ...S.btn("secondary"), display: "inline-block" }}>Load camera frame
              <input type="file" accept="image/*" hidden onChange={e => { const f = e.target.files?.[0]; if (f) setImage(URL.createObjectURL(f)); }} /></label>
            {drawing ? <>
              <div style={{ fontSize: 13, color: "#475467" }}>Choose at least four corners inside the image. Self-intersecting or zero-area zones cannot be saved.</div>
              {drawing.length >= 4 && !isValidZonePolygon(drawing) && <div role="alert" style={{ color: "#B42318", fontSize: 12 }}>The zone must be a non-self-intersecting area fully inside the image.</div>}
              <button style={S.btn("primary")} disabled={!isValidZonePolygon(drawing)} onClick={() => { onChange({ polygon: drawing }); setDrawing(null); }}>Use this zone ({drawing.length} points)</button>
              <button style={S.btn("secondary")} onClick={() => setDrawing(null)}>Cancel</button>
            </> : <button style={S.btn("secondary")} onClick={() => setDrawing([])}>✏️ Redraw zone</button>}
          </div>
        </div>
        <div style={{ display: "grid", gap: 12, alignContent: "start" }}>
          <div><div style={S.label}>Zone name</div>
            <input aria-label="Zone name" style={{ ...S.input, marginTop: 4 }} value={zone.name} onChange={e => onChange({ name: e.target.value })} /></div>
          <div><div style={S.label}>Zone ID</div>
            <input aria-label="Zone ID" style={{ ...S.input, marginTop: 4, fontFamily: "monospace" }} value={zone.id} onChange={e => onChange({ id: slug(e.target.value) })} /></div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
            <div><div style={S.label}>Open from</div><input type="time" style={S.input} value={from} onChange={e => onChange({ permitted_hours: [[e.target.value, to]] })} /></div>
            <div><div style={S.label}>Until</div><input type="time" style={S.input} value={to} onChange={e => onChange({ permitted_hours: [[from, e.target.value]] })} /></div>
          </div>
          <label style={{ display: "flex", gap: 8, fontSize: 14 }}><input type="checkbox" checked={zone.requires_access_record} onChange={e => onChange({ requires_access_record: e.target.checked })} /> Valid access record required</label>
          <div><div style={S.label}>When an animal enters</div>
            <select aria-label="Animal response" style={{ ...S.input, marginTop: 4 }} value={zone.animal_response} onChange={e => onChange({ animal_response: e.target.value as Recommendation })}>
              {RESPONSES.map(r => <option key={r}>{r}</option>)}</select></div>
          {onRemove && <button style={{ ...S.btn("secondary"), color: "#B42318" }} onClick={onRemove}>Remove zone</button>}
        </div>
      </div>
    </section>
  );
}
