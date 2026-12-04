/**
 * 📹 Cameras: the cameras the NexGuard computer watches, even when nobody has the dashboard open.
 * Admins and the chief of security add cameras (this computer's camera, a USB camera, or a network
 * security camera), choose the zones each one watches, and start or stop them; several cameras
 * are watched at the same time. Officers see which cameras are on. Events show the camera's name.
 */
import type React from "react";
import { useCallback, useEffect, useState } from "react";
import { ask, tell } from "./dialogs";
import { Chip, S, Switch } from "./ui";
import { zoneColor } from "./zones";
import FloorPlan from "./FloorPlan";
import type { EntryEvent } from "./NexGuardDetector";

export interface Camera {
  id: string; name: string; location: string; kind: "local" | "network"; label: string; zones: string[]; show: boolean;
  running: boolean; state: "never" | "starting" | "running" | "stopped" | "failed";
  started_at?: string; started_by?: string; stopped_by?: string | null; events?: number; alerts?: number;
  last_event_at?: string; message?: string;
  address?: string; index?: number | null;      // for the edit form (high ranks); never the password
}
interface ZoneRef { id: string; name: string; kind?: "area" | "door" }
type CameraBody = { name: string; location: string; kind: "local" | "network"; index: number; address: string; zones: string[]; show: boolean };

const time = (iso?: string) => (iso ? iso.slice(11, 16) : "");
const LOCAL_NAMES = ["Built-in camera", "Second camera (USB)", "Third camera (USB)", "Fourth camera (USB)", "Fifth camera (USB)"];
const sameComputer = () => ["localhost", "127.0.0.1", "::1", "[::1]"].includes(window.location.hostname);

/** The camera list, refreshed every 3 s on the Cameras page (else every 10 s). */
export function useCameras(server: boolean, fast: boolean) {
  const [list, setList] = useState<Camera[] | null>(null);
  const [canControl, setCanControl] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const refresh = useCallback(async () => {
    const r = await fetch("/api/cameras", { cache: "no-store" }).catch(() => null);
    if (r?.ok) { const d = await r.json(); setList(d.cameras); setCanControl(!!d.canControl); setUnavailable(false); }
    else if (r && (r.status === 404 || r.status === 405)) setUnavailable(true);
  }, []);
  useEffect(() => {
    if (!server) return;
    void refresh();
    const t = window.setInterval(() => void refresh(), fast ? 3000 : 10000);
    return () => window.clearInterval(t);
  }, [server, fast, refresh]);
  return { list, canControl, unavailable, refresh };
}
export type CamerasState = ReturnType<typeof useCameras>;

async function send(path: string, method: string, body?: object): Promise<{ ok: true; data: Camera } | { ok: false; text: string }> {
  try {
    const r = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
    const d = await r.json().catch(() => ({}));
    if (r.ok) return { ok: true, data: d };
    const text = typeof d.detail === "string" ? d.detail
      : r.status === 422 ? "Check the camera's details: a name, and for a network camera its address (rtsp://… or http://…)."
      : r.status === 403 ? "Only an admin or the chief of security can change cameras." : "Not done. Please try again.";
    return { ok: false, text };
  } catch { return { ok: false, text: "The NexGuard server could not be reached." }; }
}

function stateChip(c: Camera) {
  if (c.state === "running") return <Chip tone="green">Watching</Chip>;
  if (c.state === "starting") return <Chip tone="blue">Starting…</Chip>;
  if (c.state === "failed") return <Chip tone="red">Problem</Chip>;
  return <Chip tone="gray">Off</Chip>;
}

export default function CamerasPage({ cams, zones, events, onOpenEvent, onOpenLive }: {
  cams: CamerasState; zones: ZoneRef[]; events: EntryEvent[]; onOpenEvent: (id: string) => void; onOpenLive: () => void;
}) {
  const [tab, setTab] = useState<"list" | "plan">(() => (localStorage.getItem("nexguard.camerasTab") === "plan" ? "plan" : "list"));
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const { list, canControl, unavailable, refresh } = cams;
  const watching = list?.filter(c => c.running).length ?? 0;

  const act = async (c: Camera, what: "start" | "stop") => {
    setBusy(c.id);
    const r = await send(`/api/cameras/${c.id}/${what}`, "POST");
    setBusy(null);
    if (!r.ok) { tell(r.text); return; }
    if (what === "start" && c.kind === "local" && sameComputer()) window.dispatchEvent(new Event("nexguard-stop-browser-camera"));
    void refresh();
  };
  const remove = async (c: Camera) => {
    if (!(await ask({ title: `Remove “${c.name}”?`, danger: true, ok: "Remove camera",
      text: c.running ? "NexGuard stops watching it now. Its past events stay in Events to Review and Decision History."
        : "Its past events stay in Events to Review and Decision History." }))) return;
    const r = await send(`/api/cameras/${c.id}`, "DELETE");
    if (!r.ok) tell(r.text); else { tell(`“${c.name}” was removed.`, "info"); void refresh(); }
  };
  const save = async (body: CameraBody, id?: string) => {
    const r = await send(id ? `/api/cameras/${id}` : "/api/cameras", id ? "PUT" : "POST", body);
    if (!r.ok) return r.text;
    tell(id ? `“${r.data.name}” was saved${r.data.running ? " and restarted with its new settings" : ""}.` : `“${r.data.name}” was added. Press ▶ Start watching when it is ready.`, "info");
    setAdding(false); setEditing(null); void refresh();
    return null;
  };

  return (
    <section style={S.card} data-testid="cameras-page">
      <div role="tablist" style={{ display: "flex", gap: 4, marginBottom: 18, borderBottom: "1px solid #EAECF0" }}>
        {([["list", "📹 Cameras"], ["plan", "🗺 Floor plan"]] as const).map(([k, t]) => (
          <button key={k} role="tab" aria-selected={tab === k} data-testid={`tab-${k}`} onClick={() => { setTab(k); localStorage.setItem("nexguard.camerasTab", k); }}
            style={{ border: "none", background: "none", padding: "10px 14px", fontSize: 15, fontWeight: 700, cursor: "pointer", fontFamily: "inherit", marginBottom: -1,
              color: tab === k ? "#1570EF" : "#667085", borderBottom: `2px solid ${tab === k ? "#1570EF" : "transparent"}` }}>{t}</button>))}
      </div>
      {tab === "plan" ? <FloorPlan cameras={list ?? []} zones={zones} events={events} onOpenEvent={onOpenEvent} onOpenLive={onOpenLive} /> : <>
      <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap", marginBottom: 6 }}>
        <h2 style={{ ...S.h2, margin: 0 }}>Cameras</h2>
        {list && <Chip tone={watching ? "green" : "gray"}>{list.length} camera{list.length === 1 ? "" : "s"} · {watching} watching</Chip>}
        {canControl && !adding && <button data-testid="add-camera" style={{ ...S.btn("primary"), marginLeft: "auto" }}
          onClick={() => { setAdding(true); setEditing(null); }}>＋ Add camera</button>}
      </div>
      <p style={{ fontSize: 14, color: "#475467", margin: "0 0 18px", lineHeight: 1.5, maxWidth: 760 }}>
        NexGuard watches these cameras from its computer, even when nobody has this page open, several at the same time.
        Each camera watches all restricted zones or only the ones you choose, and its events show its name.</p>

      {unavailable && <div role="alert" style={{ color: "#B42318", fontSize: 14 }}>Cameras are not available: the NexGuard server needs a restart. Please ask the administrator.</div>}
      {!list && !unavailable && <div style={{ color: "#667085", fontSize: 14 }}>Loading cameras…</div>}

      {adding && <CameraForm zones={zones} onCancel={() => setAdding(false)} onSave={body => save(body)} />}

      {list && list.length === 0 && !adding && (
        <div style={{ textAlign: "center", padding: "36px 12px", border: "2px dashed #EAECF0", borderRadius: 14, color: "#667085" }}>
          <div style={{ fontSize: 34 }}>📹</div>
          <div style={{ fontWeight: 700, color: "#344054", marginTop: 6 }}>No cameras yet</div>
          <div style={{ fontSize: 14, marginTop: 4 }}>{canControl ? "Add this computer's camera or a network security camera." : "An admin or the chief of security adds the cameras."}</div>
        </div>)}

      {list && list.length > 0 && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(340px, 1fr))", gap: 16 }}>
          {list.map(c => editing === c.id
            ? <CameraForm key={c.id} camera={c} zones={zones} onCancel={() => setEditing(null)} onSave={body => save(body, c.id)} />
            : <CameraCard key={c.id} c={c} zones={zones} canControl={canControl} busy={busy === c.id}
                onStart={() => void act(c, "start")} onStop={() => void act(c, "stop")}
                onEdit={() => { setEditing(c.id); setAdding(false); }} onRemove={() => void remove(c)} />)}
        </div>)}

      {!canControl && list && <div style={{ marginTop: 16, fontSize: 13, color: "#667085" }}>Only an admin or the chief of security can add, change, start or stop cameras.</div>}
      <div style={{ marginTop: 18, fontSize: 13, color: "#667085", display: "flex", gap: 8 }}>
        <span>💡</span><span>The <b>Live camera</b> on the Live Detection page uses the camera of the browser you are using; its events are labelled with that camera's name.</span>
      </div>
      </>}
    </section>
  );
}

function ZoneChips({ ids, zones }: { ids: string[]; zones: ZoneRef[] }) {
  const chosen = zones.map((z, i) => ({ ...z, color: zoneColor(i) })).filter(z => ids.includes(z.id));
  if (!chosen.length) return <span style={{ fontSize: 13, color: "#475467" }}>All zones{zones.length ? ` (${zones.length})` : ""}</span>;
  return <span style={{ display: "inline-flex", gap: 6, flexWrap: "wrap" }}>{chosen.map(z => (
    <span key={z.id} style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 650, padding: "2px 9px", borderRadius: 999,
      border: "1px solid #EAECF0", background: "#F9FAFB", color: "#344054" }}><span style={{ width: 8, height: 8, borderRadius: 3, background: z.color }} />{z.kind === "door" ? "🚪 " : ""}{z.name}</span>))}</span>;
}

function CameraCard({ c, zones, canControl, busy, onStart, onStop, onEdit, onRemove }: {
  c: Camera; zones: ZoneRef[]; canControl: boolean; busy: boolean;
  onStart: () => void; onStop: () => void; onEdit: () => void; onRemove: () => void;
}) {
  const live = c.running;
  const accent = c.state === "failed" ? "#F04438" : live ? "#12B76A" : "#D0D5DD";
  return (
    <div data-testid="camera-card" style={{ border: "1px solid #EAECF0", borderRadius: 14, background: "linear-gradient(180deg, #FFFFFF, #FCFCFD)",
      boxShadow: live ? "0 0 0 3px rgba(18,183,106,.10)" : "none", overflow: "hidden", display: "flex", flexDirection: "column" }}>
      <div style={{ height: 4, background: accent }} />
      <div style={{ padding: 16, display: "grid", gap: 12, flex: 1, alignContent: "start" }}>
        <div style={{ display: "flex", gap: 12, alignItems: "center" }}>
          <div style={{ width: 44, height: 44, borderRadius: 12, display: "grid", placeItems: "center", fontSize: 22, flexShrink: 0,
            background: c.kind === "local" ? "linear-gradient(135deg, #D1E9FF, #B2DDFF)" : "linear-gradient(135deg, #EBE9FE, #D9D6FE)" }}>
            {c.kind === "local" ? "💻" : "📡"}</div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div data-testid="camera-name" style={{ fontWeight: 750, fontSize: 15, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{c.name}</div>
            {c.location && <div style={{ fontSize: 12, color: "#475467", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>📍 {c.location}</div>}
            <div style={{ fontSize: 12, color: "#667085", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={c.label}>{c.label}</div>
          </div>
          <span data-testid="camera-state">{stateChip(c)}</span>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <span style={{ ...S.label, fontSize: 11 }}>Watches</span><ZoneChips ids={c.zones} zones={zones} />
        </div>
        {live && <div style={{ fontSize: 13, color: "#475467", background: "#F9FAFB", border: "1px solid #F2F4F7", borderRadius: 10, padding: "8px 12px" }}>
          Since <b>{time(c.started_at)}</b>{c.started_by ? <>, started by {c.started_by}</> : null}<br />
          <b>{c.events ?? 0}</b> event{c.events === 1 ? "" : "s"} so far{c.last_event_at ? ` · last at ${time(c.last_event_at)}` : ""}
          {c.state === "starting" ? " · the first start can take a minute" : ""}</div>}
        {c.message && (c.state === "failed" || live) && <div role="alert" style={{ fontSize: 13, color: live ? "#B54708" : "#B42318", lineHeight: 1.45 }}>{c.message}</div>}
        {c.state === "stopped" && c.stopped_by && <div style={{ fontSize: 13, color: "#667085" }}>Stopped by {c.stopped_by}.</div>}
      </div>
      {canControl && (
        <div style={{ display: "flex", gap: 8, padding: "12px 16px", borderTop: "1px solid #F2F4F7", background: "#FCFCFD", alignItems: "center" }}>
          {live
            ? <button data-testid="camera-stop" disabled={busy} onClick={onStop} style={{ ...S.btn("secondary"), color: "#B42318", borderColor: "#FDA29B" }}>⏹ Stop</button>
            : <button data-testid="camera-start" disabled={busy} onClick={onStart}
                style={{ ...S.btn("primary"), background: "linear-gradient(180deg, #32D583, #12B76A)" }}>{busy ? "Starting…" : "▶ Start watching"}</button>}
          <button data-testid="camera-edit" onClick={onEdit} style={{ ...S.btn("secondary"), marginLeft: "auto" }}>✎ Edit</button>
          <button data-testid="camera-remove" aria-label={`Remove ${c.name}`} onClick={onRemove} style={{ ...S.btn("secondary"), padding: "10px 12px" }}>🗑</button>
        </div>)}
    </div>
  );
}

function CameraForm({ camera, zones, onSave, onCancel }: {
  camera?: Camera; zones: ZoneRef[]; onSave: (body: CameraBody) => Promise<string | null>; onCancel: () => void;
}) {
  const [f, setF] = useState<CameraBody>(() => ({
    name: camera?.name ?? "", location: camera?.location ?? "", kind: camera?.kind ?? "network",
    index: camera?.index ?? 0, address: camera?.address ?? "", zones: camera?.zones ?? [], show: camera?.show ?? true,
  }));
  const [error, setError] = useState(""), [saving, setSaving] = useState(false);
  const set = (patch: Partial<CameraBody>) => setF(prev => ({ ...prev, ...patch }));
  const keepsAddress = !!camera && camera.kind === "network" && f.kind === "network" && f.address === camera.address;
  const ready = f.name.trim().length > 0 && (f.kind === "local" || keepsAddress || /^(rtsps?|https?):\/\/\S{3,}$/i.test(f.address.trim()));
  const submit = async () => {
    setSaving(true); setError("");
    const err = await onSave({ ...f, name: f.name.trim(), location: f.location.trim(), address: f.address.trim() });
    setSaving(false);
    if (err) setError(err);
  };
  const tile = (k: "local" | "network", icon: string, title: string, text: string) => (
    <button type="button" aria-pressed={f.kind === k} onClick={() => set({ kind: k })}
      style={{ flex: 1, minWidth: 180, textAlign: "left", padding: 12, borderRadius: 12, cursor: "pointer", fontFamily: "inherit",
        background: f.kind === k ? "#EFF8FF" : "white", border: `2px solid ${f.kind === k ? "#1570EF" : "#EAECF0"}` }}>
      <div style={{ fontSize: 20 }}>{icon}</div>
      <div style={{ fontWeight: 700, fontSize: 14, marginTop: 2, color: "#101828" }}>{title}</div>
      <div style={{ fontSize: 12, color: "#475467", marginTop: 2 }}>{text}</div>
    </button>);
  const zoneChip = (on: boolean, label: React.ReactNode, onClick: () => void, key: string) => (
    <button key={key} type="button" aria-pressed={on} onClick={onClick}
      style={{ display: "inline-flex", alignItems: "center", gap: 6, padding: "6px 12px", borderRadius: 999, fontSize: 13, fontWeight: 600, cursor: "pointer",
        fontFamily: "inherit", border: `1px solid ${on ? "#1570EF" : "#D0D5DD"}`, background: on ? "#EFF8FF" : "white", color: on ? "#175CD3" : "#475467" }}>{label}</button>);
  const field = (label: string, child: React.ReactNode, hint?: string) => (
    <label style={{ display: "grid", gap: 6 }}><span style={{ fontSize: 13, fontWeight: 650, color: "#344054" }}>{label}</span>{child}
      {hint && <span style={{ fontSize: 12, color: "#667085" }}>{hint}</span>}</label>);

  return (
    <div data-testid="camera-form" style={{ border: "2px solid #B2DDFF", borderRadius: 14, padding: 18, background: "linear-gradient(180deg, #F5FAFF, #FFFFFF)",
      display: "grid", gap: 14, marginBottom: camera ? 0 : 18, gridColumn: camera ? undefined : "1 / -1" }}>
      <div style={{ fontWeight: 750, fontSize: 16 }}>{camera ? `Edit “${camera.name}”` : "New camera"}</div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: 12 }}>
        {field("Name", <input aria-label="Camera name" autoFocus value={f.name} maxLength={60} placeholder="e.g. Server room door"
          onChange={e => set({ name: e.target.value })} style={S.input} />)}
        {field("Location (optional)", <input aria-label="Camera location" value={f.location} maxLength={80} placeholder="e.g. Building A, floor 1"
          onChange={e => set({ location: e.target.value })} style={S.input} />)}
      </div>
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
        {tile("network", "📡", "Network security camera", "IP camera / CCTV on the network")}
        {tile("local", "💻", "Camera of this computer", "Built-in, or plugged in by USB")}
      </div>
      {f.kind === "local"
        ? field("Which camera", <select aria-label="Which camera" value={f.index} onChange={e => set({ index: +e.target.value })} style={S.input}>
            {LOCAL_NAMES.map((n, i) => <option key={i} value={i}>{n}</option>)}</select>,
            "Of the NexGuard computer (the one running the server).")
        : field("Camera address", <input aria-label="Camera address" value={f.address} maxLength={500} autoComplete="off" spellCheck={false}
            placeholder="rtsp://user:password@192.168.1.20:554/stream" onChange={e => set({ address: e.target.value })} style={S.input} />,
            keepsAddress ? "The saved password stays (shown as •••). Type a new address to replace it."
              : "Found in the camera's settings or app. It starts with rtsp:// (most cameras) or http://.")}
      <div style={{ display: "grid", gap: 8 }}>
        <span style={{ fontSize: 13, fontWeight: 650, color: "#344054" }}>Zones this camera watches</span>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {zoneChip(f.zones.length === 0, "All zones", () => set({ zones: [] }), "all")}
          {zones.map((z, i) => {
            const on = f.zones.includes(z.id);
            return zoneChip(on, <><span style={{ width: 9, height: 9, borderRadius: 3, background: zoneColor(i) }} />{z.kind === "door" ? "🚪 " : ""}{z.name}</>,
              () => setF(prev => ({ ...prev, zones: on ? prev.zones.filter(x => x !== z.id) : [...prev.zones, z.id] })), z.id);
          })}
        </div>
        <span style={{ fontSize: 12, color: "#667085" }}>Zones are drawn in Settings. A camera sees its own view, so choose the zones drawn for this camera.</span>
      </div>
      <label style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 14, color: "#344054" }}>
        <Switch on={f.show} onChange={() => set({ show: !f.show })} label="Show the live picture" />
        Show the live picture in a window on the NexGuard computer</label>
      {error && <div role="alert" style={{ fontSize: 13, padding: "8px 12px", borderRadius: 10, background: "#FEF3F2", color: "#B42318" }}>{error}</div>}
      <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
        <button type="button" style={S.btn("secondary")} onClick={onCancel}>Cancel</button>
        <button data-testid="camera-save" type="button" style={S.btn("primary")} disabled={!ready || saving} onClick={() => void submit()}>
          {saving ? "Saving…" : camera ? "Save camera" : "Add camera"}</button>
      </div>
    </div>
  );
}
