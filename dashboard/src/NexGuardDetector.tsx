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
import { Chip, S, Switch } from "./ui";
import React, { useCallback, useEffect, useRef, useState } from "react";
import CameraMonitor from "./CameraMonitor";
import CamerasPage, { useCameras } from "./Cameras";
import VideoWall from "./VideoWall";
import ClipPlayer from "./ClipPlayer";
import { HistoryFilter, NO_FILTER, filterHistory } from "./history";
import StatisticsPage from "./Statistics";
import ZonesStudio from "./ZonesStudio";
import { DialogHost, ask, tell } from "./dialogs";
import { chime, dueReminders, recordedMs } from "./reminders";
import { DAY_SHORT, DEFAULT_WORK_TIME, WorkTime, dateText, scheduleText, statusText, timeText, workTimeActive } from "./workTime";
import { desktopAlert, desktopOn, desktopPermission, desktopSupported, disableDesktop, enableDesktop } from "./desktopAlerts";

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
  kind?: "area" | "door";               // area on the floor (default) or a door frame
  permittedHours: [string, string][];   // e.g. [["08:00","18:00"]]
  requiresAccessRecord: boolean;
  animalResponse: Recommendation;
}
interface ServerZone {
  id: string; name: string; polygon: [number, number][]; permitted_hours: [string, string][];
  requires_access_record: boolean; animal_response: Recommendation; kind?: "area" | "door";
}
const runtimeZone = (zone: ServerZone): Zone => ({
  id: zone.id, name: zone.name, polygon: zone.polygon, kind: zone.kind ?? "area",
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
  recordedAt?: string | null;   // when the server stored it (for reminders)
  snapshot2?: string;           // second picture: a moment after the entry, or the person leaving
  staySeconds?: number | null;  // how long the person stayed in the zone
  stayState?: "inside" | "left" | "stopped" | null;
  camera?: string;              // name of the camera that saw it
  clip?: string;                // video clip: 5 s before and 10 s after the entry
}
const secs = (s: number) => { const r = Math.round(s); return r < 60 ? `${r} s` : `${Math.floor(r / 60)} min ${String(r % 60).padStart(2, "0")} s`; };
/** "42 s (still inside)", "1 min 05 s", "at least 12 s (camera stopped)", or "" when unknown */
export function stayText(e: Pick<EntryEvent, "staySeconds" | "stayState">) {
  if (e.staySeconds == null) return "";
  return e.stayState === "inside" ? `${secs(e.staySeconds)} (still inside)`
    : e.stayState === "stopped" ? `at least ${secs(e.staySeconds)} (camera stopped)` : secs(e.staySeconds);
}
interface AuditEntry {
  type: "event_created" | "decision" | "settings_changed" | "password_changed" | "events_cleared" | "work_time_changed";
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

function Badge({ rec }: { rec: Recommendation }) {
  return <span data-testid="badge" style={{ display: "inline-flex", alignItems: "center", gap: 6, background: REC_BG[rec], color: REC_COLOR[rec], padding: "4px 10px",
    borderRadius: 999, fontSize: 13, fontWeight: 700, whiteSpace: "nowrap" }}><span style={{ width: 7, height: 7, borderRadius: 99, background: REC_COLOR[rec] }} />{rec}</span>;
}
function StatusPill({ s }: { s: EventStatus }) {
  const map = { pending: ["Pending review", "#B54708", "#FFFAEB"], on_hold: ["On hold – awaiting confirmation", "#175CD3", "#EFF8FF"], resolved: ["Resolved", "#067647", "#ECFDF3"] } as const;
  const [t, c, bg] = map[s];
  return <span style={{ color: c, background: bg, padding: "4px 10px", borderRadius: 999, fontSize: 12, fontWeight: 650, whiteSpace: "nowrap", border: `1px solid ${bg === "#FFFAEB" ? "#FEDF89" : bg === "#EFF8FF" ? "#B2DDFF" : "#ABEFC6"}` }}>{t}</span>;
}
/** 30/11/2026 15:47:12 */
const fmt = (iso: string) => { const d = new Date(iso); return `${dateText(d)} ${hms(d)}`; };
/** Human-readable reason from a failed API response (FastAPI sends a string or a list of problems). */
export async function errorText(r: Response): Promise<string> {
  const detail = (await r.json().catch(() => null))?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d: { msg?: string }) => d.msg ?? "invalid value").join("; ");
  return `server error ${r.status}`;
}
type Me = { username: string; role: string; demoPassword?: boolean };
/** admin and chief of security: may switch work time and add / start / stop cameras */
const HIGH_RANKS = ["admin", "chief"];
const ROLE_NAME: Record<string, string> = { officer: "security officer", chief: "chief of security", admin: "admin" };

/* ======================================================================== */
/* 5. DEFAULT DATA                                                          */
/* ======================================================================== */
/* ======================================================================== */
/* 6. MAIN COMPONENT                                                        */
/* ======================================================================== */
type Page = "monitor" | "cameras" | "stats" | "events" | "review" | "change" | "confirm" | "recorded" | "history" | "audit" | "settings";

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
  const [toasts, setToasts] = useState<(EntryEvent & { upgraded?: boolean })[]>([]);
  const [desktop, setDesktop] = useState(desktopOn);
  const [stayLimit, setStayLimit] = useState(60);
  const [secondShot, setSecondShot] = useState(2);
  const [whatsapp, setWhatsapp] = useState<WhatsAppStatus | null>(null);
  const [workTimeChanged, setWorkTimeChanged] = useState<{ by: string; at: string } | null>(null);
  const role = props.me?.role ?? "", highRank = HIGH_RANKS.includes(role);
  const cams = useCameras(server, page === "cameras" || page === "monitor");
  // the header stays at the top; the Settings save bar sticks just below it, whatever its height
  const headerRef = useRef<HTMLElement>(null);
  useEffect(() => {
    const h = headerRef.current;
    if (!h) return;
    const set = () => document.documentElement.style.setProperty("--nx-header", `${h.offsetHeight}px`);
    set();
    const ro = new ResizeObserver(set); ro.observe(h);
    return () => ro.disconnect();
  }, []);
  const watching = cams.list?.filter(c => c.running).length ?? 0;
  const lastRec = useRef(new Map<string, Recommendation>());
  const [settings, setSettings] = useState<{ retention_days: number } | null>(null);
  const [settingsError, setSettingsError] = useState("");
  const [configuredZones, setConfiguredZones] = useState<Zone[]>([]);
  const [wt, setWt] = useState<WorkTime>(DEFAULT_WORK_TIME);
  const [clockTick, setClockTick] = useState(() => Date.now());          // work hours start and end by themselves
  useEffect(() => { const t = window.setInterval(() => setClockTick(Date.now()), 5000); return () => window.clearInterval(t); }, []);
  const workTime = workTimeActive(new Date(clockTick), wt);
  const [workTimeBusy, setWorkTimeBusy] = useState(false);
  const [reminderMinutes, setReminderMinutes] = useState(5);
  const [reminderIds, setReminderIds] = useState<string[]>([]);
  const remindedAt = useRef(new Map<string, number>());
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
    // work time switched or zones edited (by any admin, or in config.json): shown at once
    stream.addEventListener("settings", () => { window.dispatchEvent(new Event("nexguard-settings")); });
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
        setWt(data.work_time ?? { ...DEFAULT_WORK_TIME, enabled: !!data.work_time_mode });
        if (data.reminder_minutes > 0) setReminderMinutes(data.reminder_minutes);
        if (typeof data.stay_escalate_seconds === "number") setStayLimit(data.stay_escalate_seconds);
        if (typeof data.second_snapshot_seconds === "number") setSecondShot(data.second_snapshot_seconds);
        setWhatsapp(data.whatsapp ?? null);
        setWorkTimeChanged(data.work_time_changed ?? null);
        setSettingsError("");
      } catch (err) {
        if (active) setSettingsError(err instanceof Error ? err.message : "Could not load detection settings.");
      }
    };
    void loadSettings();
    const onPush = () => { void loadSettings(); };
    window.addEventListener("nexguard-settings", onPush);
    const again = window.setInterval(() => { void loadSettings(); }, 30000);   // in case the push is missed
    return () => { active = false; window.clearInterval(again); window.removeEventListener("nexguard-settings", onPush); };
  }, [server, applyConfiguredZones]);

  /* ---------- Alert officers about every new human event that needs review ---------- */
  const [backTo, setBackTo] = useState<"events" | "history">("events");
  const [historyFilter, setHistoryFilter] = useState<HistoryFilter>(NO_FILTER);   // kept while opening events
  const openEvent = (id: string, from: "events" | "history" = "events") => { setBackTo(from); setSelectedId(id); setPage("review"); window.scrollTo(0, 0); };
  useEffect(() => {
    const before = lastRec.current;
    lastRec.current = new Map(events.map(e => [e.id, e.recommendation]));
    if (seenIds.current === null) { if (loaded.current) seenIds.current = new Set(events.map(e => e.id)); return; }
    const fresh = events.filter(e => !seenIds.current!.has(e.id));
    fresh.forEach(e => seenIds.current!.add(e.id));
    const wanted = (e: EntryEvent) => e.category === "human" && e.status !== "resolved" && e.recommendation !== "Ignore";
    const alerts: (EntryEvent & { upgraded?: boolean })[] = fresh.filter(wanted);
    // the person stayed too long: the event became Escalate
    const upgraded = events.filter(e => before.has(e.id) && before.get(e.id) !== "Escalate" && e.recommendation === "Escalate" && wanted(e))
      .map(e => ({ ...e, upgraded: true }));
    const all = [...upgraded, ...alerts];
    if (all.length) {
      const ids = new Set(all.map(e => e.id));
      setToasts(prev => [...all, ...prev.filter(t => !ids.has(t.id))].slice(0, 3));
      setTimeout(() => setToasts(prev => prev.filter(t => !all.includes(t))), 8000);
      all.forEach(e => desktopAlert(e.upgraded ? `🚨 NexGuard: now Escalate` : `🔔 NexGuard: ${e.recommendation}`,
        `${e.upgraded ? `Stayed ${stayText(e)} in ${e.zoneName}` : `Person in ${e.zoneName} at ${hms(new Date(e.timestamp))}`}. Click to review.`,
        `${e.id}${e.upgraded ? "-up" : ""}`, () => openEvent(e.id)));
    }
  }, [events, server]);

  const [pwModal, setPwModal] = useState(false);
  const [notice, setNotice] = useState("");

  // decision-in-progress
  const [pendingDecision, setPendingDecision] = useState<{ decision: Recommendation; overrideReason?: string } | null>(null);
  const [rcModal, setRcModal] = useState(false);
  const savingDecision = useRef(false);
  const [decisionBusy, setDecisionBusy] = useState(false);

  const selected = events.find(e => e.id === selectedId) ?? null;

  const updateEvent = async (id: string, patch: Partial<EntryEvent>): Promise<boolean> => {
    if (savingDecision.current) return false;
    savingDecision.current = true;
    setDecisionBusy(true);
    try {
      if (server) {
        const r = await fetch(`/api/events/${encodeURIComponent(id)}/decision`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: patch.status, finalDecision: patch.finalDecision, overrideReason: patch.overrideReason, secondGuard: patch.secondGuard }),
        });
        if (!r.ok) {
          tell(`Decision not saved: ${await errorText(r)}`);
          void refresh();
          return false;
        }
      }
      setEvents(prev => prev.map(e => (e.id === id ? { ...e, ...patch } : e)));
      if (server) void refresh();
      return true;
    } catch {
      tell("Decision not saved: the server could not be reached. Please try again.");
      if (server) void refresh();
      return false;
    } finally {
      savingDecision.current = false;
      setDecisionBusy(false);
    }
  };

  const record = async (decision: Recommendation, extra: Partial<EntryEvent> = {}) => {
    if (!selected) return;
    if (!await updateEvent(selected.id, { status: "resolved", finalDecision: decision, reviewer, decidedAt: toLocalISO(new Date()), ...extra })) return;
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

  /* ---------- reminder: an event nobody has treated after N minutes (again every N minutes) ---------- */
  const queueRef = useRef(queue); queueRef.current = queue;
  useEffect(() => {
    if (!server) return;
    const check = () => {
      const due = dueReminders(queueRef.current, remindedAt.current, Date.now(), reminderMinutes);
      if (!due.length) return;
      setReminderIds(ids => [...new Set([...due.map(e => e.id), ...ids])]);
      chime();
      desktopAlert(`⏰ NexGuard: ${due.length === 1 ? "1 event" : `${due.length} events`} not treated yet`,
        due.slice(0, 3).map(e => `${e.recommendation} · ${e.zoneName}`).join("\n"), `reminder-${Date.now()}`, () => setPage("events"));
    };
    check();
    const timer = window.setInterval(check, 5000);
    return () => window.clearInterval(timer);
  }, [server, reminderMinutes]);
  const reminders = queue.filter(e => e.status === "pending" && reminderIds.includes(e.id))
    .sort((a, b) => recordedMs(a) - recordedMs(b));
  useEffect(() => {
    document.title = reminders.length ? `(⏰ ${reminders.length}) NexGuard` : "NexGuard";
  }, [reminders.length]);
  const waitedMinutes = (e: EntryEvent) => Math.max(reminderMinutes, Math.floor((Date.now() - recordedMs(e)) / 60000));

  /** Saves the work-time switch (and the hours when given); returns a problem, or null when saved. */
  const putWorkTime = async (body: Partial<WorkTime> & { enabled: boolean }): Promise<string | null> => {
    setWorkTimeBusy(true);
    try {
      const r = await fetch("/api/admin/work-time", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (!r.ok) return r.status === 404 || r.status === 405 ? "Not changed: the NexGuard server needs a restart. Please ask the administrator."
        : `Not changed: ${await errorText(r)}`;
      const d = await r.json();
      setWt(d.work_time ?? { ...wt, enabled: !!d.work_time_mode });
      setWorkTimeChanged({ by: props.me?.username ?? "", at: toLocalISO(new Date()) });
      return null;
    } catch { return "Not changed: the NexGuard server could not be reached."; }
    finally { setWorkTimeBusy(false); }
  };
  const toggleWorkTime = async () => {
    const next = !wt.enabled;                      // switched at once: the banner shows it, and it switches back the same way
    const problem = await putWorkTime({ enabled: next });
    if (problem) tell(problem);
  };

  const toggleDesktop = async () => {
    if (desktop) { disableDesktop(); setDesktop(false); return; }
    if (!desktopSupported()) { tell("This browser can't show desktop alerts. Use a recent Safari, Chrome, Edge or Firefox."); return; }
    if (await enableDesktop()) {
      setDesktop(true);
      desktopAlert("✅ NexGuard desktop alerts are on", "You'll get an alert for each new event, escalation and reminder while NexGuard is in the background.", "desktop-test", undefined, true);
    } else if (desktopPermission() === "denied") {
      tell("Desktop alerts are blocked for this site. Safari: Safari menu → Settings → Websites → Notifications → allow localhost. " +
        "Chrome/Edge: click the icon left of the address → Notifications → Allow. Then press the button again.");
    }
  };

  return (
    <div style={S.page}>
      <DialogHost />
      <header ref={headerRef} style={S.header}>
        <button data-testid="home" title={server ? "Home screen (sign out)" : "Home"}
          onClick={() => {
            if (!server) { setPage("monitor"); return; }
            void ask({ title: "Sign out?", text: "You will go back to the home screen.", ok: "Sign out" }).then(yes => yes && props.onLogout());
          }}
          style={{ fontWeight: 800, fontSize: 18, color: "white", background: "transparent", border: "none", padding: "4px 6px",
            borderRadius: 8, cursor: "pointer", fontFamily: "inherit", whiteSpace: "nowrap" }}
          onMouseEnter={e => { e.currentTarget.style.background = "rgba(255,255,255,.1)"; }}
          onMouseLeave={e => { e.currentTarget.style.background = "transparent"; }}>🛡️ NexGuard</button>
        <nav style={{ display: "flex", gap: 6 }}>
          <button style={S.nav(page === "monitor")} onClick={() => setPage("monitor")}>Live Detection</button>
          {server && <button data-testid="nav-cameras" style={S.nav(page === "cameras")} onClick={() => setPage("cameras")}>
            Cameras {watching > 0 && <span style={{ background: "#12B76A", borderRadius: 999, padding: "1px 8px", marginLeft: 6, fontSize: 12 }}>{watching} on</span>}</button>}
          <button style={S.nav(["events", "review", "change", "confirm", "recorded"].includes(page))} onClick={() => setPage("events")}>
            Events to Review {queue.length > 0 && <span data-testid="queue-count" style={{ background: "#D92D20", borderRadius: 999, padding: "1px 8px", marginLeft: 6 }}>{queue.length}</span>}
          </button>
          <button style={S.nav(page === "history" || page === "audit")} onClick={() => setPage("history")}>Decision History</button>
          {server && highRank && <button data-testid="nav-stats" style={S.nav(page === "stats")} onClick={() => setPage("stats")}>Statistics</button>}
          {server && (role === "admin" || role === "chief") && <button style={S.nav(page === "settings")} onClick={() => setPage("settings")}>Settings</button>}
        </nav>
        <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
          {server && <LiveClock style={{ fontSize: 13, opacity: .85, marginRight: 4, whiteSpace: "nowrap" }} />}
          {server && <button data-testid="work-time" aria-pressed={wt.enabled} disabled={!highRank || workTimeBusy}
            onClick={() => void toggleWorkTime()}
            title={highRank ? `Work hours ${scheduleText(wt)}. ${statusText(new Date(), wt)} Click to switch ${wt.enabled ? "off" : "on"}.`
              : "Only an admin or the chief of security can change work-time mode"}
            style={{ ...S.nav(false), border: "1px solid rgba(255,255,255,.3)", marginRight: 8,
              background: workTime ? "#F79009" : "transparent", color: workTime ? "#101828" : "white",
              cursor: highRank ? "pointer" : "default", opacity: workTimeBusy ? 0.6 : 1 }}>
            👷 {!wt.enabled ? "Work time off" : workTime ? `Work time · until ${wt.end}` : `Work ${wt.start}–${wt.end}`}</button>}
          {server && <button data-testid="desktop-alerts" aria-pressed={desktop} onClick={() => void toggleDesktop()}
            title="System notifications for new events, escalations and reminders when NexGuard is in the background"
            style={{ ...S.nav(false), border: "1px solid rgba(255,255,255,.3)", background: desktop ? "#12B76A" : "transparent" }}>
            {desktop ? "🔔 Alerts on" : "🔕 Alerts off"}</button>}
          {server ? <AccountMenu name={props.me?.username ?? ""} role={ROLE_NAME[role] ?? role}
            onPassword={() => setPwModal(true)} onLogout={props.onLogout} /> : <input aria-label="Reviewer" value={reviewer} onChange={e => setReviewer(e.target.value)} style={{ ...S.input, width: 130, padding: "5px 8px" }} />}
        </div>
      </header>

      <main style={S.main}>
        {settingsError && <div role="alert" style={{ ...S.card, color: "#B42318" }}>{settingsError}</div>}
        {server && workTime && (
          <div data-testid="work-time-banner" style={{ ...S.card, borderLeft: "6px solid #F79009", fontSize: 14 }}>
            <b>👷 Work time is active until {wt.end}.</b> Staff are at work: people in the zones are not reported, badge or not.
            Zones set to stay watched during work time still alert.{highRank ? " Turn it off with the 👷 button at the top or in Settings." : ""}
          </div>)}
        {notice && <div role="status" style={{ ...S.card, color: "#067647", fontWeight: 600 }}>✅ {notice}</div>}
        {/* stays mounted so the live camera keeps detecting while officers review events */}
        <div style={{ display: page === "monitor" ? "block" : "none" }}>
          {server && <VideoWall cams={cams} active={page === "monitor"} onOpenCameras={() => setPage("cameras")} />}
          <CameraMonitor zones={configuredZones} server={server} onLocalEvent={ev => setEvents(prev => [ev, ...prev])}
            stayLimitSeconds={stayLimit} secondSnapshotSeconds={secondShot} watching={watching} onOpenCameras={() => setPage("cameras")} />
        </div>
        {page === "cameras" && server && <CamerasPage cams={cams} zones={configuredZones} events={events} onOpenEvent={id => openEvent(id)} onOpenLive={() => setPage("monitor")} />}

        {page === "events" && (
          <>
            <section style={S.card}>
              <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 14 }}>
                <h2 style={{ ...S.h2, margin: 0 }}>Events to Review</h2>
                {server && props.me?.role === "admin" && queue.length > 0 &&
                  <button data-testid="clear-review" style={{ ...S.btn("secondary"), marginLeft: "auto", color: "#B42318" }} onClick={async () => {
                    if (!(await ask({ title: `Delete all ${queue.length} events waiting for review?`, danger: true, ok: "Delete events",
                      text: "Their snapshots are deleted too. Events with a final decision stay in Decision History. This cannot be undone." }))) return;
                    const r = await fetch("/api/admin/events/clear-review", { method: "POST" }).catch(() => null);
                    if (!r?.ok) {
                      tell(!r ? "Not cleared: the NexGuard server could not be reached. Please ask the administrator."
                        : r.status === 404 || r.status === 405 ? "Not cleared: the NexGuard server needs a restart. Please ask the administrator."
                        : `Not cleared: ${await errorText(r)}`);
                      return;
                    }
                    const { deleted_events } = await r.json();
                    setNotice(`${deleted_events} events deleted from Events to Review.`);
                    setTimeout(() => setNotice(""), 6000);
                    void refresh();
                  }}>🗑 Clear events to review</button>}
              </div>
              {queue.length === 0 ? <p style={{ color: "#667085" }}>No events waiting. Events appear here as soon as a camera sees someone in a restricted zone (Live Detection).</p> : (
                <table style={{ width: "100%", borderCollapse: "collapse" }}>
                  <thead><tr>{["Time", "Restricted zone", "Detected", "Snapshot", "Time in zone", "AI recommendation", "Status", ""].map(h => <th key={h} style={S.th}>{h}</th>)}</tr></thead>
                  <tbody>{queue.map(e => (
                    <tr key={e.id} data-testid="queue-row" style={{ borderLeft: `4px solid ${REC_COLOR[e.recommendation]}` }}>
                      <td style={S.td}>{fmt(e.timestamp)}</td>
                      <td style={S.td}>{e.zoneName}{e.camera && <div data-testid="queue-camera" style={{ fontSize: 12, color: "#667085", marginTop: 2 }}>📹 {e.camera}</div>}</td>
                      <td style={S.td}><span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontWeight: 600 }}>
                        <span style={{ width: 8, height: 8, borderRadius: 99, background: CAT_COLOR[e.category] }} />{e.category === "human" ? "Person" : e.detectedClass}</span></td>
                      <td style={S.td}><div style={{ display: "flex", gap: 4 }}><SnapshotPreview src={e.snapshot} alt={`Snapshot for ${e.id}`} />
                        {e.snapshot2 && <SnapshotPreview src={e.snapshot2} alt={`Second snapshot for ${e.id}`} />}</div></td>
                      <td style={S.td} data-testid="stay">{stayText(e) || <span style={{ color: "#98A2B3" }}>—</span>}</td>
                      <td style={S.td}><Badge rec={e.recommendation} /></td>
                      <td style={S.td}><StatusPill s={e.status} /></td>
                      <td style={{ ...S.td, textAlign: "right" }}>
                        <button style={{ ...S.btn("primary"), padding: "9px 16px", whiteSpace: "nowrap" }} onClick={() => { setSelectedId(e.id); setPage("review"); }}>Review →</button>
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
            <button style={{ ...S.btn("secondary"), marginBottom: 16 }} onClick={() => setPage(backTo)}>{backTo === "history" ? "← Back to Decision History" : "← Back to events"}</button>
            <h2 style={S.h2}>Review Event · {selected.id}</h2>
            <div style={{ display: "grid", gridTemplateColumns: "1.3fr 1fr", gap: 24 }}>
              <div style={{ display: "grid", gap: 14, alignContent: "start" }}>
                {selected.clip
                  ? <figure style={{ margin: 0 }}>
                      <figcaption style={{ ...S.label, marginBottom: 6 }}>🎞 Video · 5 s before to 10 s after the entry</figcaption>
                      <ClipPlayer key={selected.id} src={selected.clip} eventId={selected.id} />
                    </figure>
                  : server && Date.now() - new Date(selected.recordedAt ?? selected.timestamp).getTime() < 30000
                    ? <div style={{ fontSize: 13, color: "#667085", background: "#F9FAFB", border: "1px solid #EAECF0", borderRadius: 10, padding: "10px 12px" }}>
                        🎞 The video clip is being recorded: it appears here about 10 s after the entry.</div>
                    : null}
                {selected.snapshot
                  ? <div style={{ display: "grid", gap: 12, gridTemplateColumns: selected.clip ? "1fr 1fr" : "1fr" }}>
                      <figure style={{ margin: 0 }}>
                        <figcaption style={{ ...S.label, marginBottom: 6 }}>① Entering the zone · {hms(new Date(selected.timestamp))}</figcaption>
                        <SnapshotPreview src={selected.snapshot} alt="Event footage: entering" style={{ width: "100%", borderRadius: 10, border: "1px solid #EAECF0" }} />
                      </figure>
                      {selected.snapshot2
                        ? <figure style={{ margin: 0 }} data-testid="snapshot2">
                            <figcaption style={{ ...S.label, marginBottom: 6 }}>② {selected.stayState === "left" && (selected.staySeconds ?? 0) < secondShot ? "Leaving the zone" : `Inside, ${secondShot} s later`}</figcaption>
                            <SnapshotPreview src={selected.snapshot2} alt="Event footage: second picture" style={{ width: "100%", borderRadius: 10, border: "1px solid #EAECF0" }} />
                          </figure>
                        : <div style={{ fontSize: 13, color: "#667085" }}>② Second picture: {selected.stayState ? "not available" : `taken ${secondShot} s after the entry…`}</div>}
                    </div>
                  : <div style={{ aspectRatio: "16/9", background: "#101828", color: "#98A2B3", borderRadius: 10, display: "grid", placeItems: "center" }}>No picture for this event</div>}
              </div>
              <div style={{ display: "grid", gap: 14, alignContent: "start" }}>
                <Field k="Restricted zone" v={selected.zoneName} />
                {selected.camera && <Field k="Camera" v={selected.camera} />}
                <Field k="Timestamp" v={fmt(selected.timestamp)} />
                <div><div style={S.label}>Time in zone</div>
                  <div data-testid="stay-review" style={{ fontSize: 15, marginTop: 4, fontWeight: (selected.staySeconds ?? 0) >= stayLimit && stayLimit > 0 ? 700 : 400,
                    color: (selected.staySeconds ?? 0) >= stayLimit && stayLimit > 0 ? "#B42318" : undefined }}>
                    {stayText(selected) || "not measured yet"}
                    {stayLimit > 0 && <span style={{ fontSize: 12, color: "#667085", fontWeight: 400 }}> · escalated after {secs(stayLimit)}</span>}</div></div>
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
                          disabled={decisionBusy} onClick={() => { setPendingDecision({ decision: r }); setPage("change"); }}>{r}</button>)}
                    </div></div>
                ) : selected.status === "pending" ? (
                  <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                    <button style={S.btn("primary")} disabled={decisionBusy} onClick={() => {
                      if (selected.recommendation === "Request Confirmation") setRcModal(true);
                      else if (selected.recommendation === "Escalate") { setPendingDecision({ decision: "Escalate" }); setPage("confirm"); }
                      else record(selected.recommendation);
                    }}>Accept recommendation</button>
                    <button style={S.btn("secondary")} disabled={decisionBusy} onClick={() => { setPendingDecision(null); setPage("change"); }}>Choose a different response</button>
                  </div>
                ) : <div>Final decision: {selected.finalDecision && <Badge rec={selected.finalDecision} />} by {selected.reviewer}</div>}
              </div>
            </div>
          </section>
        )}

        {page === "change" && selected && (
          <ChangeResponse key={selected.id} ev={selected} initialChoice={selected.status === "on_hold" ? pendingDecision?.decision : undefined} busy={decisionBusy} onCancel={() => setPage("review")} onSubmit={async (decision, reason) => {
            if (decision === "Escalate") { setPendingDecision({ decision, overrideReason: reason }); setPage("confirm"); }
            else if (decision === "Request Confirmation") {
              if (!await updateEvent(selected.id, { status: "on_hold", overrideReason: reason, reviewer })) return;
              setPendingDecision({ decision, overrideReason: reason }); setPage("recorded");
            } else record(decision, { overrideReason: reason });
          }} />
        )}

        {page === "confirm" && selected && pendingDecision && (
          <ConfirmEscalation ev={selected} busy={decisionBusy} reason={pendingDecision.overrideReason} onCancel={() => setPage("review")}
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

        {page === "settings" && highRank && <SettingsPage admin={role === "admin"} workTime={wt} busy={workTimeBusy} changed={workTimeChanged}
          onToggle={() => void toggleWorkTime()} onSchedule={sched => putWorkTime({ enabled: wt.enabled, ...sched })}
          alerts={<AlertSettings admin={role === "admin"} whatsapp={whatsapp} desktop={desktop} onDesktop={() => void toggleDesktop()}
            onWhatsApp={setWhatsapp} />}
          zones={saveRef => <Settings events={events} saveRef={saveRef} onSaved={(zones, retentionDays) => {
            setSettings({ retention_days: retentionDays });
            applyConfiguredZones(zones);
            setSettingsError("");
            window.dispatchEvent(new Event("nexguard-settings"));      // new timings for the camera
          }} />} />}
        {page === "history" && <History events={resolved} admin={props.me?.role === "admin"} retentionDays={settings?.retention_days} onAudit={() => setPage("audit")}
          onOpen={id => openEvent(id, "history")} filter={historyFilter} onFilter={setHistoryFilter} />}
        {page === "audit" && props.me?.role === "admin" && <AuditLog onBack={() => setPage("history")} />}
        {page === "stats" && server && highRank && <StatisticsPage events={events} />}
      </main>
      <Footer />

      {rcModal && selected && (
        <Modal>
          <h3 style={{ marginTop: 0 }}>Keep this event on hold?</h3>
          <p>This event will remain in the review queue because it requires human confirmation. Do you want to accept the AI's recommendation or override it?</p>
          <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
            <button style={S.btn("secondary")} disabled={decisionBusy} onClick={() => { setRcModal(false); setPendingDecision(null); setPage("change"); }}>Override response</button>
            <button style={S.btn("primary")} disabled={decisionBusy} onClick={async () => {
              const saved = await updateEvent(selected.id, { status: "on_hold", reviewer });
              setRcModal(false);
              if (saved) { setPendingDecision({ decision: "Request Confirmation" }); setPage("recorded"); }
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
        {reminders.length > 0 && (
          <div data-testid="reminder" role="alert" style={{ background: "#FFFAEB", border: "2px solid #DC6803", borderRadius: 10, padding: "12px 16px",
            boxShadow: "0 8px 24px rgba(16,24,40,.25)", width: 340 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <div style={{ fontWeight: 800, flex: 1 }}>⏰ Reminder: {reminders.length === 1 ? "1 event is" : `${reminders.length} events are`} not treated yet</div>
              <button aria-label="Hide reminder" onClick={() => setReminderIds([])}
                style={{ border: "none", background: "transparent", cursor: "pointer", fontSize: 16, color: "#475467" }}>✕</button>
            </div>
            {reminders.slice(0, 3).map(e => (
              <div key={e.id} data-testid="reminder-event" onClick={() => { setSelectedId(e.id); setPage("review"); }}
                style={{ fontSize: 13, color: "#344054", padding: "6px 0", borderTop: "1px solid #FEDF89", cursor: "pointer" }}>
                <b style={{ color: REC_COLOR[e.recommendation] }}>{e.recommendation}</b> · {e.zoneName} · waiting {waitedMinutes(e)} min
                <span style={{ color: "#1570EF" }}> · Review →</span>
              </div>))}
            {reminders.length > 3 && <div style={{ fontSize: 13, color: "#1570EF", cursor: "pointer", paddingTop: 4 }} onClick={() => setPage("events")}>
              + {reminders.length - 3} more in Events to Review →</div>}
          </div>)}
        {toasts.map(t => (
          <div key={t.id} data-testid="toast" role="alert" onClick={() => { setSelectedId(t.id); setPage("review"); setToasts(prev => prev.filter(x => x.id !== t.id)); }}
            style={{ background: "white", borderLeft: `6px solid ${REC_COLOR[t.recommendation]}`, borderRadius: 10, padding: "12px 16px", boxShadow: "0 8px 24px rgba(16,24,40,.2)", cursor: "pointer", width: 320 }}>
            <div style={{ fontWeight: 700 }}>{t.upgraded ? `🚨 Now Escalate: stayed ${stayText(t)}` : `🔔 New ${t.recommendation} event`}</div>
            <div style={{ fontSize: 13, color: "#475467" }}>{t.category} ({t.detectedClass}) · {t.zoneName} · {hms(new Date(t.timestamp))}</div>
            <div style={{ fontSize: 12, color: "#1570EF", marginTop: 4 }}>Click to review →</div>
          </div>))}
      </div>
    </div>
  );
}

/** Signed-in user: initial and name; the menu holds Change password and Log out. */
function AccountMenu({ name, role, onPassword, onLogout }: { name: string; role: string; onPassword: () => void; onLogout: () => void }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const close = () => setOpen(false);
    window.addEventListener("click", close);
    return () => window.removeEventListener("click", close);
  }, [open]);
  const item: React.CSSProperties = { display: "block", width: "100%", textAlign: "left", padding: "10px 14px", border: "none", background: "white",
    fontSize: 14, cursor: "pointer", color: "#344054" };
  return (
    <div style={{ position: "relative" }}>
      <button data-testid="account" aria-expanded={open} onClick={e => { e.stopPropagation(); setOpen(o => !o); }}
        style={{ display: "flex", alignItems: "center", gap: 8, background: open ? "rgba(255,255,255,.16)" : "transparent", border: "1px solid rgba(255,255,255,.25)",
          borderRadius: 999, padding: "4px 12px 4px 4px", color: "white", cursor: "pointer" }}>
        <span style={{ width: 28, height: 28, borderRadius: 99, background: "#1570EF", display: "grid", placeItems: "center", fontWeight: 800, fontSize: 13 }}>
          {name.slice(0, 1).toUpperCase()}</span>
        <span style={{ textAlign: "left", lineHeight: 1.15 }}>
          <span data-testid="user" style={{ display: "block", fontWeight: 700, fontSize: 13 }}>{name}</span>
          <span style={{ display: "block", fontSize: 11, opacity: .7 }}>{role}</span>
        </span>
        <span style={{ fontSize: 10, opacity: .7 }}>▼</span>
      </button>
      {open && <div role="menu" onClick={e => e.stopPropagation()} style={{ position: "absolute", right: 0, top: "calc(100% + 6px)", minWidth: 190, background: "white",
        borderRadius: 12, boxShadow: "0 12px 32px rgba(16,24,40,.25)", overflow: "hidden", zIndex: 60 }}>
        <button role="menuitem" style={item} onClick={() => { setOpen(false); onPassword(); }}>🔑 Change password</button>
        <button role="menuitem" data-testid="logout" style={{ ...item, color: "#B42318", borderTop: "1px solid #EAECF0" }} onClick={() => { setOpen(false); onLogout(); }}>↪ Log out</button>
      </div>}
    </div>
  );
}

function Footer() {
  return <footer style={{ textAlign: "center", fontSize: 12, color: "#98A2B3", padding: "18px 0 26px" }}>
    NexGuard 1.5 · © 2026 NexGuard</footer>;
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
    <div style={{ ...S.page, display: "grid", placeItems: "center", gridTemplateRows: "1fr auto" }}>
      <form onSubmit={submit} style={{ ...S.card, width: 360 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 4 }}>
          <div style={{ fontWeight: 800, fontSize: 22 }}>🛡️ NexGuard</div></div>
        <div style={{ color: "#475467", marginBottom: 4, fontSize: 14 }}>Restricted-area security for campuses</div>
        <div style={{ color: "#667085", marginBottom: 18, fontSize: 12 }}>Authorized security staff only</div>
        <div style={S.label}>Username</div>
        <input aria-label="Username" style={{ ...S.input, margin: "4px 0 12px" }} value={username} onChange={e => setU(e.target.value)} autoFocus />
        <div style={S.label}>Password</div>
        <input aria-label="Password" type="password" style={{ ...S.input, margin: "4px 0 12px" }} value={password} onChange={e => setP(e.target.value)} />
        {err && <div style={{ color: "#D92D20", fontSize: 13, marginBottom: 10 }}>{err}</div>}
        <button type="submit" style={{ ...S.btn("primary"), width: "100%" }}>Log in</button>
      </form>
      <Footer />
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
  const url = failures && !src.startsWith("data:") ? `${src}${src.includes("?") ? "&" : "?"}retry=${failures}` : src;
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

function ChangeResponse({ ev, initialChoice, busy, onCancel, onSubmit }: { ev: EntryEvent; initialChoice?: Recommendation; busy: boolean; onCancel: () => void; onSubmit: (r: Recommendation, reason: string) => void }) {
  const options: Recommendation[] = ev.status === "on_hold" ? ["Ignore", "Notify", "Escalate"] : overrideResponses(ev.recommendation);
  const [choice, setChoice] = useState<Recommendation | null>(initialChoice && options.includes(initialChoice) ? initialChoice : null);
  const [reason, setReason] = useState("");
  return (
    <section style={{ ...S.card, maxWidth: 640, margin: "0 auto" }}>
      <h2 style={S.h2}>{ev.status === "on_hold" ? "Confirm a final response" : "Change Response"}</h2>
      <p style={{ fontSize: 14 }}>The AI recommended <Badge rec={ev.recommendation} />. Choose a response and explain your decision.</p>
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
        <button style={{ ...S.btn("primary"), opacity: choice && reason.trim() && !busy ? 1 : 0.5 }} disabled={busy || !choice || !reason.trim()} onClick={() => choice && onSubmit(choice, reason.trim())}>{busy ? "Saving…" : "Submit decision"}</button>
      </div>
    </section>
  );
}

function ConfirmEscalation({ ev, busy, reason, onCancel, onConfirm }: { ev: EntryEvent; busy: boolean; reason?: string; onCancel: () => void; onConfirm: (secondGuard: string) => void }) {
  const [guard, setGuard] = useState("");
  return (
    <section style={{ ...S.card, maxWidth: 560, margin: "40px auto" }}>
      <h2 style={{ ...S.h2, color: REC_COLOR.Escalate }}>Confirm escalation</h2>
      <p style={{ fontSize: 15 }}>You are about to escalate the <b>{ev.category}</b> entry into <b>{ev.zoneName}</b> at {hms(new Date(ev.timestamp))}. NexGuard does not take any action itself – your security team will respond according to procedure.</p>
      {reason && <div style={{ marginBottom: 12 }}><div style={S.label}>Officer justification</div><p style={{ whiteSpace: "pre-wrap" }}>{reason}</p></div>}
      <div style={S.label}>Second authorized guard (optional)</div>
      <input aria-label="Second guard" value={guard} onChange={e => setGuard(e.target.value)} style={{ ...S.input, margin: "6px 0 16px" }} placeholder="Name of confirming guard" />
      <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
        <button style={S.btn("secondary")} onClick={onCancel}>Cancel</button>
        <button style={S.btn("danger")} disabled={busy} onClick={() => onConfirm(guard.trim())}>{busy ? "Saving…" : "Confirm escalation"}</button>
      </div>
    </section>
  );
}

function History({ events, admin, retentionDays, onAudit, onOpen, filter: f, onFilter: setF }: {
  events: EntryEvent[]; admin?: boolean; retentionDays?: number; onAudit: () => void; onOpen: (id: string) => void;
  filter: HistoryFilter; onFilter: React.Dispatch<React.SetStateAction<HistoryFilter>>;
}) {
  const [limit, setLimit] = useState(100);
  const set = (patch: Partial<HistoryFilter>) => { setF(prev => ({ ...prev, ...patch })); setLimit(100); };
  const shown = filterHistory(events, f);
  const options = (pick: (e: EntryEvent) => string | undefined) => [...new Set(events.map(pick).filter(Boolean) as string[])].sort();
  const zones = options(e => e.zoneName), cameras = options(e => e.camera), officers = options(e => e.reviewer);
  const active = JSON.stringify(f) !== JSON.stringify(NO_FILTER);
  const download = (kind: "csv" | "json") => {
    const rows = shown.map(e => ({ event: e.id, zone: e.zoneName, camera: e.camera ?? "", time: e.timestamp, detected: `${e.category}/${e.detectedClass}`, time_in_zone: stayText(e), ai_recommendation: e.recommendation, final_decision: e.finalDecision ?? "", reviewer: e.reviewer ?? "", second_guard: e.secondGuard ?? "", override_reason: e.overrideReason ?? "", decided_at: e.decidedAt ?? "" }));
    const body = kind === "json" ? JSON.stringify(rows, null, 2)
      : [Object.keys(rows[0] ?? { event: "" }).join(","), ...rows.map(r => Object.values(r).map(v => `"${String(v).replace(/"/g, '""')}"`).join(","))].join("\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([body], { type: kind === "json" ? "application/json" : "text/csv" }));
    a.download = `nexguard_decision_history${active ? "_filtered" : ""}.${kind}`; a.click();
  };
  const sel = (label: string, value: string, list: string[], onChange: (v: string) => void, all: string) => (
    <select aria-label={label} value={value} onChange={e => onChange(e.target.value)} style={{ ...S.input, width: "auto", minWidth: 140, padding: "8px 30px 8px 10px" }}>
      <option value="">{all}</option>{list.map(v => <option key={v} value={v}>{v}</option>)}</select>);
  const RECS: Recommendation[] = ["Escalate", "Request Confirmation", "Notify", "Ignore"];
  return (
    <section style={S.card}>
      <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
        <h2 style={{ ...S.h2, margin: 0 }}>Decision History</h2>
        <span data-testid="history-count" style={{ fontSize: 13, color: "#667085" }}>{active ? `${shown.length} of ${events.length} decisions` : `${events.length} decisions`}</span>
        <div style={{ marginLeft: "auto", display: "flex", gap: 8 }}>
          <button style={S.btn("secondary")} disabled={!shown.length} onClick={() => download("csv")}>Export CSV</button>
          <button style={S.btn("secondary")} disabled={!shown.length} onClick={() => download("json")}>Export JSON</button>
          {admin && <button style={S.btn("secondary")} onClick={onAudit}>Full audit log</button>}
        </div>
      </div>
      {retentionDays !== undefined && <p style={{ fontSize: 13, color: "#667085", margin: "8px 0 0" }}>Records and footage are kept for {retentionDays} days, then deleted automatically.{active ? " Exports contain the decisions shown." : ""}</p>}

      <div data-testid="history-filters" style={{ marginTop: 16, padding: 14, background: "#F9FAFB", border: "1px solid #EAECF0", borderRadius: 12, display: "grid", gap: 10 }}>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          <div style={{ position: "relative", flex: "1 1 260px" }}>
            <span style={{ position: "absolute", left: 12, top: "50%", transform: "translateY(-50%)", color: "#98A2B3" }}>🔍</span>
            <input aria-label="Search decisions" value={f.text} onChange={e => set({ text: e.target.value })}
              placeholder="Search: event, zone, camera, officer, reason…" style={{ ...S.input, paddingLeft: 36 }} />
          </div>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13, color: "#475467" }}>From
            <input aria-label="From date" type="date" value={f.from} onChange={e => set({ from: e.target.value })} style={{ ...S.input, width: 150, padding: "8px 10px" }} /></label>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13, color: "#475467" }}>to
            <input aria-label="To date" type="date" value={f.to} onChange={e => set({ to: e.target.value })} style={{ ...S.input, width: 150, padding: "8px 10px" }} /></label>
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          {sel("Zone", f.zone, zones, v => set({ zone: v }), "All zones")}
          {cameras.length > 0 && sel("Camera", f.camera, cameras, v => set({ camera: v }), "All cameras")}
          {sel("AI recommendation", f.ai, RECS, v => set({ ai: v }), "Any AI recommendation")}
          {sel("Final decision", f.final, RECS, v => set({ final: v }), "Any final decision")}
          {sel("Officer", f.officer, officers, v => set({ officer: v }), "All officers")}
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13, color: "#344054" }}>
            <input type="checkbox" checked={f.overridden} onChange={e => set({ overridden: e.target.checked })} /> Overridden only</label>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13, color: "#344054" }}>
            <input type="checkbox" checked={f.video} onChange={e => set({ video: e.target.checked })} /> With video</label>
          {active && <button data-testid="clear-filters" style={{ ...S.btn("secondary"), padding: "7px 12px", marginLeft: "auto" }} onClick={() => set(NO_FILTER)}>✕ Clear filters</button>}
        </div>
      </div>

      {events.length === 0 ? <p style={{ color: "#667085" }}>No decisions recorded yet.</p>
        : shown.length === 0 ? <p style={{ color: "#667085", marginTop: 16 }}>No decision matches these filters.</p> : (<>
        <table style={{ width: "100%", borderCollapse: "collapse", marginTop: 14 }}>
          <thead><tr>{["Event", "Location", "Date & time", "AI recommendation", "Final decision", "Reviewer", "Override reason"].map(h => <th key={h} style={S.th}>{h}</th>)}</tr></thead>
          <tbody>{shown.slice(0, limit).map(e => (
            <tr key={e.id} data-testid="history-row" onClick={() => onOpen(e.id)} style={{ cursor: "pointer" }} title="Open this event">
              <td style={S.td}>{e.id}<div style={{ fontSize: 12, color: "#667085" }}>{e.category} ({e.detectedClass}){e.clip ? " · 🎞 video" : ""}</div></td>
              <td style={S.td}>{e.zoneName}{e.camera && <div style={{ fontSize: 12, color: "#667085" }}>📹 {e.camera}</div>}</td><td style={S.td}>{fmt(e.timestamp)}</td>
              <td style={S.td}><Badge rec={e.recommendation} /></td>
              <td style={S.td}>{e.finalDecision && <Badge rec={e.finalDecision} />}</td>
              <td style={S.td}>{e.reviewer}{e.secondGuard && <div style={{ fontSize: 12, color: "#667085" }}>+ {e.secondGuard}</div>}</td>
              <td style={S.td}>{e.overrideReason ?? "—"}</td>
            </tr>))}
          </tbody>
        </table>
        {shown.length > limit && <div style={{ textAlign: "center", marginTop: 12 }}>
          <button style={S.btn("secondary")} onClick={() => setLimit(l => l + 100)}>Show more ({shown.length - limit} more)</button></div>}
      </>)}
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

/* ======================================================================== */
/* 9. ADMIN SETTINGS (FR1): zones, hours, rules, retention                  */
/* ======================================================================== */

/** Live date and time (30/11/2026 15:47), updated every second. */
function LiveClock({ style }: { style?: React.CSSProperties }) {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => { const t = window.setInterval(() => setNow(new Date()), 1000); return () => window.clearInterval(t); }, []);
  return <span data-testid="clock" style={style}>🕒 {dateText(now)} {timeText(now)}</span>;
}

/** Settings: one Save button at the top (sticky), for the work-time schedule and, for admins, zones,
 *  timings and cleanup. The work-time switch and the alert buttons act at once. */
function SettingsPage({ admin, workTime, busy, changed, onToggle, onSchedule, alerts, zones }: {
  admin: boolean; workTime: WorkTime; busy: boolean; changed: { by: string; at: string } | null;
  onToggle: () => void; onSchedule: (s: Pick<WorkTime, "start" | "end" | "days">) => Promise<string | null>;
  alerts: React.ReactNode; zones: (saveRef: React.MutableRefObject<(() => Promise<{ ok: boolean; text: string }>) | null>) => React.ReactNode;
}) {
  const [draft, setDraft] = useState({ start: workTime.start, end: workTime.end, days: workTime.days });
  const [saving, setSaving] = useState(false), [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const zonesSave = useRef<(() => Promise<{ ok: boolean; text: string }>) | null>(null);
  const scheduleDirty = draft.start !== workTime.start || draft.end !== workTime.end || [...draft.days].sort().join() !== [...workTime.days].sort().join();
  useEffect(() => { if (!scheduleDirty) setDraft({ start: workTime.start, end: workTime.end, days: workTime.days }); },   // switched elsewhere
    [workTime.start, workTime.end, workTime.days.join()]);
  const save = async () => {
    setSaving(true); setMsg(null);
    const done: string[] = [], problems: string[] = [];
    if (scheduleDirty) {
      if (!draft.days.length) problems.push("Work time needs at least one day.");
      else { const err = await onSchedule(draft); if (err) problems.push(err); else done.push("work-time hours"); }
    }
    if (admin && zonesSave.current) {
      const r = await zonesSave.current();
      if (r.ok) done.push("zones and timings"); else problems.push(r.text);
    }
    setSaving(false);
    setMsg(problems.length ? { ok: false, text: problems.join(" ") } : { ok: true, text: done.length ? `Saved: ${done.join(" and ")}. Cameras use the new settings at once.` : "Nothing to save." });
    if (!problems.length) setTimeout(() => setMsg(null), 6000);
  };
  const active = workTimeActive(new Date(), { ...workTime });
  return (
    <>
      <div data-testid="settings-bar" style={{ position: "sticky", top: "var(--nx-header, 64px)", zIndex: 30, background: "rgba(255,255,255,.92)",
        backdropFilter: "blur(10px)", WebkitBackdropFilter: "blur(10px)", padding: "12px 18px", margin: "0 0 18px", display: "flex", alignItems: "center", gap: 14,
        flexWrap: "wrap", border: "1px solid #EAECF0", borderRadius: 14, boxShadow: "0 8px 24px rgba(16,24,40,.08)" }}>
        <h2 style={{ ...S.h2, margin: 0 }}>Settings</h2>
        <span style={{ fontSize: 12, color: "#667085" }}>{admin ? "Admin" : "Chief of security"} · every change is recorded in the audit log</span>
        {msg && <span role="status" style={{ fontSize: 14, fontWeight: 600, color: msg.ok ? "#067647" : "#B42318" }}>{msg.ok ? "✅ " : ""}{msg.text}</span>}
        <button data-testid="save-settings" disabled={saving} onClick={() => void save()} style={{ ...S.btn("primary"), marginLeft: "auto", minWidth: 150 }}>
          {saving ? "Saving…" : "💾 Save changes"}</button>
      </div>

      <section style={{ ...S.card, borderLeft: `6px solid ${active ? "#F79009" : workTime.enabled ? "#FEC84B" : "#D0D5DD"}` }} data-testid="work-time-card">
        <div style={{ display: "flex", alignItems: "flex-start", gap: 16, flexWrap: "wrap" }}>
          <div style={{ fontSize: 34 }}>👷</div>
          <div style={{ flex: 1, minWidth: 280 }}>
            <h2 style={{ ...S.h2, margin: 0 }}>Work time <span style={{ marginLeft: 8, fontSize: 13, padding: "3px 10px", borderRadius: 999,
              background: active ? "#FEF0C7" : "#F2F4F7", color: active ? "#B54708" : "#475467" }}>{!workTime.enabled ? "OFF" : active ? "ACTIVE NOW" : "ON · waiting for work hours"}</span></h2>
            <div style={{ fontSize: 14, color: "#475467", marginTop: 6, lineHeight: 1.5 }}>
              During work hours, staff work in the restricted zones: people seen in a zone are <b>not reported</b>, with or
              without a badge, also outside the zone's own allowed hours. After work hours, each zone's hours and badge rule apply
              again. A zone can be set to <b>stay watched during work time</b> (Restricted zones → 👷 During work time).</div>
            <div data-testid="work-time-status" style={{ marginTop: 8, fontSize: 14 }}>
              <LiveClock style={{ fontWeight: 700, marginRight: 8 }} /> {statusText(new Date(), workTime)}</div>
            {changed && <div style={{ marginTop: 4, fontSize: 13, color: "#667085" }}>Last changed by <b>{changed.by}</b> on {fmt(changed.at)}.</div>}
          </div>
          <button data-testid="work-time-settings" disabled={busy} onClick={onToggle}
            style={{ ...S.btn("primary"), minWidth: 190, background: workTime.enabled ? "white" : "#F79009", border: "1px solid #F79009", color: workTime.enabled ? "#B54708" : "#101828" }}>
            {workTime.enabled ? (active ? "Turn OFF now" : "Turn work time OFF") : "Turn work time ON"}</button>
        </div>
        <div style={{ marginTop: 16, background: "#F9FAFB", border: "1px solid #EAECF0", borderRadius: 10, padding: 14, display: "grid", gap: 12 }}>
          <div style={{ fontWeight: 700, fontSize: 14 }}>Work hours</div>
          <div style={{ display: "flex", gap: 16, alignItems: "center", flexWrap: "wrap", fontSize: 14 }}>
            <label>Start <input aria-label="Work start" type="time" value={draft.start} onChange={e => { const v = e.target.value; setDraft(d => ({ ...d, start: v })); }}
              style={{ ...S.input, width: 120, display: "inline-block", marginLeft: 6 }} /></label>
            <label>End <input aria-label="Work end" type="time" value={draft.end} onChange={e => { const v = e.target.value; setDraft(d => ({ ...d, end: v })); }}
              style={{ ...S.input, width: 120, display: "inline-block", marginLeft: 6 }} /></label>
            {draft.start > draft.end && <span style={{ color: "#475467" }}>Night shift: ends the next morning.</span>}
            {draft.start === draft.end && <span style={{ color: "#475467" }}>Same start and end: all day.</span>}
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {DAY_SHORT.map((d, i) => {
              const on = draft.days.includes(i);
              return <button key={d} type="button" aria-pressed={on} data-testid={`day-${d}`}
                onClick={() => setDraft(d => ({ ...d, days: d.days.includes(i) ? d.days.filter(x => x !== i) : [...d.days, i].sort() }))}
                style={{ padding: "6px 12px", borderRadius: 999, fontSize: 13, fontWeight: 600, cursor: "pointer",
                  border: `1px solid ${on ? "#F79009" : "#D0D5DD"}`, background: on ? "#FEF0C7" : "white", color: on ? "#B54708" : "#667085" }}>{d}</button>;
            })}
          </div>
          <div style={{ fontSize: 13, color: scheduleDirty ? "#B54708" : "#667085" }}>
            {scheduleDirty ? "Changed: press 💾 Save changes at the top." : `Work hours: ${scheduleText(workTime)}.`} You can switch work time off at any moment, also during work hours.</div>
        </div>
      </section>

      {alerts}
      {admin && zones(zonesSave)}
    </>
  );
}

/** Phone alerts on WhatsApp, as /api/settings reports them (numbers and token details for admins only). */
interface WhatsAppStatus {
  configured: boolean; business?: string; phones?: number;
  recipients?: string[]; send_snapshot?: boolean; template?: string; template_language?: string; phone_number_id?: string;
}
type SendResult = { to: string; ok: boolean; error: string | null };

function AlertSettings({ admin, whatsapp, desktop, onDesktop, onWhatsApp }: {
  admin: boolean; whatsapp: WhatsAppStatus | null; desktop: boolean; onDesktop: () => void; onWhatsApp: (s: WhatsAppStatus) => void;
}) {
  const connected = !!whatsapp?.configured;
  const [phoneId, setPhoneId] = useState(""), [token, setToken] = useState(""), [showToken, setShowToken] = useState(false);
  const [phones, setPhones] = useState<string[]>(whatsapp?.recipients ?? []), [newPhone, setNewPhone] = useState("");
  const [photos, setPhotos] = useState(whatsapp?.send_snapshot ?? true);
  const [template, setTemplate] = useState(whatsapp?.template ?? ""), [lang, setLang] = useState(whatsapp?.template_language ?? "en");
  const [changeKeys, setChangeKeys] = useState(false);
  const [busy, setBusy] = useState(false), [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [results, setResults] = useState<SendResult[]>([]);
  useEffect(() => {                                 // loaded or changed elsewhere
    if (!whatsapp?.configured) return;
    setPhones(whatsapp.recipients ?? []); setPhotos(whatsapp.send_snapshot ?? true);
    setTemplate(whatsapp.template ?? ""); setLang(whatsapp.template_language ?? "en");
  }, [whatsapp?.configured, (whatsapp?.recipients ?? []).join(), whatsapp?.send_snapshot, whatsapp?.template, whatsapp?.template_language]);

  const digits = (s: string) => s.replace(/[^\d]/g, "").replace(/^00/, "");
  const addPhone = () => {
    const d = digits(newPhone);
    if (d.length < 8 || d.length > 15) { setMsg({ ok: false, text: "Write the phone number with its country code, e.g. +212 612 345 678." }); return; }
    if (!phones.some(p => digits(p) === d)) setPhones([...phones, `+${d}`]);
    setNewPhone(""); setMsg(null);
  };
  const needKeys = !connected || changeKeys;
  const ready = phones.length > 0 && (!needKeys || (/^\d{5,30}$/.test(phoneId.trim()) && token.trim().length >= 20)) && !busy;
  const dirty = connected && (phones.join() !== (whatsapp?.recipients ?? []).join() || photos !== (whatsapp?.send_snapshot ?? true)
    || template !== (whatsapp?.template ?? "") || lang !== (whatsapp?.template_language ?? "en") || changeKeys);

  const connect = async () => {
    setBusy(true); setMsg(null); setResults([]);
    try {
      const body: Record<string, unknown> = { recipients: phones, send_snapshot: photos, template: template.trim(), template_language: lang.trim() || "en" };
      if (needKeys) { body.phone_number_id = phoneId.trim(); body.access_token = token.trim(); }
      const r = await fetch("/api/admin/whatsapp", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (!r.ok) { setMsg({ ok: false, text: await errorText(r) }); return; }
      const d = await r.json();
      setToken(""); setPhoneId(""); setChangeKeys(false); onWhatsApp(d); setResults(d.results ?? []);
      setMsg({ ok: true, text: `${connected ? "Saved" : "Connected"}: ${d.business}. A test message was sent to each phone.` });
    } catch { setMsg({ ok: false, text: "The NexGuard server could not be reached." }); }
    finally { setBusy(false); }
  };
  const test = async () => {
    setBusy(true); setMsg(null); setResults([]);
    const r = await fetch("/api/admin/whatsapp/test", { method: "POST" }).catch(() => null);
    setBusy(false);
    if (r?.ok) { setResults((await r.json()).results ?? []); } else setMsg({ ok: false, text: r ? await errorText(r) : "The NexGuard server could not be reached." });
  };
  const disconnect = async () => {
    if (!(await ask({ title: "Turn off WhatsApp alerts?", text: "No more messages will be sent to the phones. To turn them on again, the access token is needed.", ok: "Turn off", danger: true }))) return;
    const r = await fetch("/api/admin/whatsapp", { method: "DELETE" }).catch(() => null);
    if (r?.ok) { onWhatsApp({ configured: false }); setResults([]); setPhones([]); setMsg({ ok: true, text: "WhatsApp alerts are off." }); }
  };

  const tile = (bg: string, icon: string) => <div style={{ width: 44, height: 44, borderRadius: 12, background: bg, display: "grid", placeItems: "center",
    fontSize: 22, flexShrink: 0, boxShadow: "inset 0 0 0 1px rgba(255,255,255,.4)" }}>{icon}</div>;
  const panel: React.CSSProperties = { border: "1px solid #EAECF0", borderRadius: 14, padding: 18, background: "linear-gradient(180deg, #FFFFFF, #FCFCFD)", display: "grid", gap: 12, alignContent: "start" };
  const small: React.CSSProperties = { fontSize: 13, fontWeight: 650, color: "#344054" };
  const steps = [
    <>On <b>developers.facebook.com</b>, create an app and add <b>WhatsApp</b>. On its <b>API Setup</b> page, copy the <b>Phone number ID</b> and the <b>access token</b>.</>,
    <>Add the phones that get the alerts below, with their country code.</>,
    <>From each phone, send any message (e.g. “hi”) to the NexGuard WhatsApp number, then press <b>Connect</b>.</>,
  ];
  return (
    <section style={S.card} data-testid="alert-settings">
      <div style={{ display: "flex", alignItems: "baseline", gap: 10, marginBottom: 16 }}>
        <h2 style={{ ...S.h2, margin: 0 }}>Alerts</h2>
        <span style={{ fontSize: 13, color: "#667085" }}>How officers hear about new events</span>
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: 16, alignItems: "start" }}>
        {/* ---------- desktop ---------- */}
        <div style={panel}>
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            {tile("linear-gradient(135deg, #D1E9FF, #B2DDFF)", "🖥")}
            <div style={{ flex: 1 }}>
              <div style={{ fontWeight: 700, fontSize: 15 }}>Desktop alerts</div>
              <div style={{ fontSize: 12, color: "#667085" }}>This browser only</div>
            </div>
            <Switch on={desktop} onChange={onDesktop} label="Desktop alerts" testId="desktop-switch" />
          </div>
          <div style={{ fontSize: 14, color: "#475467", lineHeight: 1.5 }}>
            A notification on this computer for each new event, escalation and reminder, while NexGuard is in the background.</div>
          <div><Chip tone={desktop ? "green" : "gray"}>{desktop ? "On in this browser" : "Off"}</Chip></div>
          <div style={{ fontSize: 12, color: "#98A2B3" }}>Each officer turns it on in their own browser.</div>
        </div>

        {/* ---------- phone (WhatsApp) ---------- */}
        <div style={panel} data-testid="whatsapp-card">
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            {tile("linear-gradient(135deg, #DCFAE6, #A6F4C5)", "💬")}
            <div style={{ flex: 1 }}>
              <div style={{ fontWeight: 700, fontSize: 15 }}>WhatsApp alerts</div>
              <div style={{ fontSize: 12, color: "#667085" }}>On the officers' phones</div>
            </div>
            <Chip tone={connected ? "green" : whatsapp === null ? "orange" : "gray"}>{connected ? "Connected" : whatsapp === null ? "Unavailable" : "Not connected"}</Chip>
          </div>
          <div style={{ fontSize: 14, color: "#475467", lineHeight: 1.5 }}>{connected
            ? <>Messages come from <b>{whatsapp?.business}</b> to <b>{whatsapp?.phones} phone{whatsapp?.phones === 1 ? "" : "s"}</b>: every new event (with the entry picture), escalations and reminders.</>
            : "A WhatsApp message on the officers' phones for every new event, even when nobody is at the computer."}</div>
          {!admin && !connected && <div style={{ fontSize: 13, color: "#667085" }}>Ask the administrator to connect WhatsApp.</div>}

          {admin && whatsapp !== null && <>
            {!connected && <ol style={{ listStyle: "none", margin: 0, padding: 0, display: "grid", gap: 10 }}>
              {steps.map((step, i) => (
                <li key={i} style={{ display: "flex", gap: 10, alignItems: "flex-start", fontSize: 14, color: "#344054", lineHeight: 1.45 }}>
                  <span style={{ width: 24, height: 24, borderRadius: 99, background: "#ECFDF3", color: "#067647", fontWeight: 800, fontSize: 12,
                    display: "grid", placeItems: "center", flexShrink: 0, border: "1px solid #ABEFC6" }}>{i + 1}</span>
                  <span>{step}</span>
                </li>))}
            </ol>}

            {needKeys && <div style={{ display: "grid", gap: 8 }}>
              <input aria-label="Phone number ID" inputMode="numeric" autoComplete="off" placeholder="Phone number ID (digits)"
                value={phoneId} onChange={e => setPhoneId(e.target.value)} style={S.input} />
              <div style={{ position: "relative" }}>
                <input aria-label="Access token" type={showToken ? "text" : "password"} autoComplete="off" placeholder="Access token"
                  value={token} onChange={e => setToken(e.target.value)} style={{ ...S.input, paddingRight: 64 }} />
                <button type="button" onClick={() => setShowToken(v => !v)} style={{ position: "absolute", right: 6, top: "50%", transform: "translateY(-50%)",
                  border: "none", background: "transparent", color: "#1570EF", fontSize: 12, fontWeight: 700, cursor: "pointer" }}>{showToken ? "Hide" : "Show"}</button>
              </div>
            </div>}

            <div style={{ display: "grid", gap: 8 }}>
              <span style={small}>Phones that get the alerts</span>
              {phones.length > 0 && <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>{phones.map(p => (
                <span key={p} data-testid="wa-phone" style={{ display: "inline-flex", alignItems: "center", gap: 6, padding: "4px 6px 4px 10px", borderRadius: 999,
                  background: "#F9FAFB", border: "1px solid #EAECF0", fontSize: 13, fontWeight: 600, fontVariantNumeric: "tabular-nums" }}>📱 {p}
                  <button type="button" aria-label={`Remove ${p}`} onClick={() => setPhones(phones.filter(x => x !== p))}
                    style={{ border: "none", background: "#EAECF0", borderRadius: 99, width: 20, height: 20, cursor: "pointer", fontSize: 11, color: "#475467" }}>✕</button></span>))}</div>}
              <div style={{ display: "flex", gap: 8 }}>
                <input aria-label="Add a phone" inputMode="tel" placeholder="+212 612 345 678" value={newPhone}
                  onChange={e => setNewPhone(e.target.value)} onKeyDown={e => { if (e.key === "Enter") addPhone(); }} style={{ ...S.input, flex: 1 }} />
                <button type="button" style={S.btn("secondary")} disabled={!newPhone.trim()} onClick={addPhone}>＋ Add</button>
              </div>
            </div>
            <label style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 14, color: "#344054" }}>
              <Switch on={photos} onChange={() => setPhotos(p => !p)} label="Include the entry picture" />
              Include the entry picture in each message</label>
            <details style={{ fontSize: 13, color: "#475467" }}>
              <summary style={{ cursor: "pointer", fontWeight: 650, color: "#344054" }}>Advanced: message template</summary>
              <div style={{ display: "grid", gap: 8, marginTop: 8, lineHeight: 1.5 }}>
                <span>WhatsApp delivers alerts only to phones that wrote to the NexGuard number in the last 24 hours. To reach phones at any time,
                  create an approved template in WhatsApp Manager with one variable in its text (e.g. “NexGuard alert: {"{{1}}"}”) and enter its name.</span>
                <div style={{ display: "flex", gap: 8 }}>
                  <input aria-label="Template name" placeholder="Template name, e.g. nexguard_alert" value={template}
                    onChange={e => setTemplate(e.target.value.toLowerCase())} style={{ ...S.input, flex: 1 }} />
                  <input aria-label="Template language" placeholder="en" value={lang} onChange={e => setLang(e.target.value)} style={{ ...S.input, width: 80 }} />
                </div>
              </div>
            </details>

            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {(!connected || dirty) && <button data-testid="wa-connect" style={S.btn("primary")} disabled={!ready} onClick={() => void connect()}>
                {busy ? "Connecting…" : connected ? "Save" : "Connect"}</button>}
              {connected && !dirty && <button style={S.btn("secondary")} disabled={busy} onClick={() => void test()}>{busy ? "Sending…" : "Send a test message"}</button>}
              {connected && !changeKeys && <button style={S.btn("secondary")} onClick={() => setChangeKeys(true)}>Change token</button>}
              {connected && <button style={{ ...S.btn("secondary"), color: "#B42318", borderColor: "#FDA29B", marginLeft: "auto" }} onClick={() => void disconnect()}>Turn off</button>}
            </div>
          </>}
          {msg && <div role="status" style={{ fontSize: 13, padding: "8px 12px", borderRadius: 10, background: msg.ok ? "#ECFDF3" : "#FEF3F2", color: msg.ok ? "#067647" : "#B42318" }}>{msg.text}</div>}
          {results.length > 0 && <div data-testid="wa-results" style={{ display: "grid", gap: 4, fontSize: 13 }}>{results.map(r => (
            <div key={r.to} style={{ color: r.ok ? "#067647" : "#B42318" }}>{r.ok ? "✓" : "✕"} {r.to}: {r.ok ? "test message sent" : r.error}</div>))}
            {results.some(r => r.ok) && <div style={{ color: "#667085" }}>Not received? Send “hi” from that phone to the NexGuard WhatsApp number and try again.</div>}</div>}
        </div>
      </div>
    </section>
  );
}

function Settings({ events, onSaved, saveRef }: { events: EntryEvent[]; onSaved: (zones: ServerZone[], retentionDays: number) => void;
  saveRef: React.MutableRefObject<(() => Promise<{ ok: boolean; text: string }>) | null> }) {
  const [zones, setZones] = useState<ServerZone[] | null>(null);
  const [retention, setRetention] = useState(30);
  const [timing, setTiming] = useState({ stay_escalate_seconds: 60, second_snapshot_seconds: 2, reminder_minutes: 5 });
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
      setTiming({ stay_escalate_seconds: d.stay_escalate_seconds ?? 60, second_snapshot_seconds: d.second_snapshot_seconds ?? 2, reminder_minutes: d.reminder_minutes ?? 5 });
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

  const save = async (): Promise<{ ok: boolean; text: string }> => {
    setMsg(null);
    const bad = zones.filter(z => !z.name.trim() || !isValidZonePolygon(z.polygon));
    if (bad.length) return { ok: false, text: `Not saved: fix the zone${bad.length > 1 ? "s" : ""} ${bad.map(z => `“${z.name || "(no name)"}”`).join(", ")} (a name and a shape whose sides don't cross).` };
    try {
      const r = await fetch("/api/admin/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ zones, retention_days: retention, ...timing }) });
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        const detail = Array.isArray(d.detail) ? d.detail.map((e: { msg: string }) => e.msg).join("; ") : d.detail;
        throw new Error(`Not saved: ${detail ?? r.status}`);
      }
      const saved = await r.json();
      onSaved(saved.zones, saved.retention_days);
      await load();
      return { ok: true, text: "Saved." };
    } catch (err) {
      const text = err instanceof Error ? err.message : "Not saved: unexpected error.";
      setMsg({ ok: false, text });
      return { ok: false, text };
    }
  };
  saveRef.current = save;
  return (
    <>
      {(msg || loadError) && <section style={S.card}>
        {msg && <div role="status" style={{ padding: 10, borderRadius: 8, background: msg.ok ? "#ECFDF3" : "#FEE4E2", color: msg.ok ? "#067647" : "#B42318", fontSize: 14 }}>{msg.text}</div>}
        {loadError && <div role="alert" style={{ marginTop: msg ? 12 : 0, color: "#B42318" }}>{loadError}</div>}
      </section>}

      <ZonesStudio zones={zones} onChange={next => setZones(next as ServerZone[])} isValid={isValidZonePolygon} />

      <section style={S.card} data-testid="timing-settings">
        <h2 style={S.h2}>Time in zone and reminders</h2>
        <div style={{ display: "grid", gap: 10, fontSize: 14 }}>
          <label>⏱ Escalate a person who stays in a zone longer than{" "}
            <input aria-label="Escalate after seconds" type="number" min={0} max={86400} value={timing.stay_escalate_seconds}
              onChange={e => setTiming({ ...timing, stay_escalate_seconds: Number(e.target.value) })} style={{ ...S.input, width: 90, display: "inline-block" }} /> seconds
            <span style={{ color: "#667085" }}> (0 = never)</span></label>
          <label>📸 Take the second picture{" "}
            <input aria-label="Second picture after seconds" type="number" min={0.5} max={60} step={0.5} value={timing.second_snapshot_seconds}
              onChange={e => setTiming({ ...timing, second_snapshot_seconds: Number(e.target.value) })} style={{ ...S.input, width: 90, display: "inline-block" }} /> seconds after the person enters</label>
          <label>⏰ Remind officers about an untreated event after{" "}
            <input aria-label="Reminder minutes" type="number" min={1} max={1440} value={timing.reminder_minutes}
              onChange={e => setTiming({ ...timing, reminder_minutes: Number(e.target.value) })} style={{ ...S.input, width: 90, display: "inline-block" }} /> minutes, then again every {timing.reminder_minutes} minutes</label>
        </div>
      </section>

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

