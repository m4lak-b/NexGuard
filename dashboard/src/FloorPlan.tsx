/**
 * 🗺 Floor plan: a picture of the building with the cameras and zones placed on it. A place
 * lights up red when someone enters it, and shows how many events there wait for a decision.
 * Admins and the chief of security upload the plan and drag the cameras and zones into place.
 */
import type React from "react";
import { useEffect, useRef, useState } from "react";
import type { Camera } from "./Cameras";
import type { EntryEvent } from "./NexGuardDetector";
import { ask, tell } from "./dialogs";
import { S } from "./ui";
import { zoneColor } from "./zones";

interface Marker { kind: "camera" | "zone"; id: string; x: number; y: number }
interface ZoneRef { id: string; name: string; kind?: "area" | "door" }
const ALERT_SECONDS = 120;

export default function FloorPlan({ cameras, zones, events, onOpenEvent, onOpenLive }: {
  cameras: Camera[]; zones: ZoneRef[]; events: EntryEvent[]; onOpenEvent: (id: string) => void; onOpenLive: () => void;
}) {
  const [markers, setMarkers] = useState<Marker[]>([]);
  const [image, setImage] = useState(false), [version, setVersion] = useState(0);
  const [canEdit, setCanEdit] = useState(false), [loaded, setLoaded] = useState(false);
  const [editing, setEditing] = useState<Marker[] | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now());
  const box = useRef<HTMLDivElement>(null);
  const drag = useRef<number | null>(null);
  useEffect(() => { const t = window.setInterval(() => setNow(Date.now()), 2000); return () => window.clearInterval(t); }, []);
  const load = async () => {
    const r = await fetch("/api/floorplan", { cache: "no-store" }).catch(() => null);
    if (r?.ok) { const d = await r.json(); setMarkers(d.markers); setImage(d.image); setCanEdit(d.canEdit); }
    setLoaded(true);
  };
  useEffect(() => { void load(); }, []);

  const shown = editing ?? markers;
  const key = (m: Marker) => `${m.kind}:${m.id}`;
  const camera = (id: string) => cameras.find(c => c.id === id);
  const zone = (id: string) => zones.find(z => z.id === id);
  const label = (m: Marker) => (m.kind === "camera" ? camera(m.id)?.name : zone(m.id)?.name);
  const exists = (m: Marker) => !!label(m);
  const related = (m: Marker) => events.filter(e => e.category === "human" && (m.kind === "zone" ? e.zoneId === m.id : !!e.camera && e.camera === camera(m.id)?.name));
  const waiting = (m: Marker) => related(m).filter(e => e.status !== "resolved");
  const alert = (m: Marker) => related(m).some(e => e.status !== "resolved" && now - new Date(e.recordedAt ?? e.timestamp).getTime() < ALERT_SECONDS * 1000);

  const upload = async (file?: File) => {
    if (!file) return;
    const r = await fetch("/api/floorplan/image", { method: "PUT", headers: { "Content-Type": "application/octet-stream" }, body: file }).catch(() => null);
    if (!r?.ok) { const d = await r?.json().catch(() => ({})); tell(typeof d?.detail === "string" ? d.detail : "The plan could not be uploaded."); return; }
    setImage(true); setVersion(v => v + 1); if (!editing) setEditing([...markers]);
  };
  const save = async () => {
    const r = await fetch("/api/floorplan", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ markers: editing }) }).catch(() => null);
    if (!r?.ok) { tell("The floor plan could not be saved."); return; }
    setMarkers((await r.json()).markers); setEditing(null); tell("Floor plan saved.", "info");
  };
  const place = (m: Marker) => setEditing(list => [...(list ?? []).filter(x => key(x) !== key(m)), m]);
  const unplaced: Marker[] = [...cameras.map(c => ({ kind: "camera" as const, id: c.id, x: 0.5, y: 0.5 })),
    ...zones.map(z => ({ kind: "zone" as const, id: z.id, x: 0.5, y: 0.5 }))].filter(m => !shown.some(x => key(x) === key(m)));
  const point = (e: React.PointerEvent) => {
    const r = box.current!.getBoundingClientRect();
    return { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) };
  };

  if (!loaded) return <div style={{ color: "#667085", fontSize: 14 }}>Loading the floor plan…</div>;
  if (!image && !editing) return (
    <div style={{ textAlign: "center", padding: "40px 12px", border: "2px dashed #EAECF0", borderRadius: 14, color: "#667085" }}>
      <div style={{ fontSize: 36 }}>🗺</div>
      <div style={{ fontWeight: 700, color: "#344054", marginTop: 6 }}>No floor plan yet</div>
      <div style={{ fontSize: 14, marginTop: 4, marginBottom: 14 }}>{canEdit ? "Upload a plan of the building (PNG or JPEG), then place the cameras and zones on it." : "An admin or the chief of security adds the building's plan."}</div>
      {canEdit && <label style={{ ...S.btn("primary"), display: "inline-block" }}>⬆ Upload a plan
        <input data-testid="plan-upload" type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={e => { void upload(e.target.files?.[0]); e.target.value = ""; }} /></label>}
    </div>);

  return (
    <div data-testid="floor-plan" style={{ display: "grid", gridTemplateColumns: editing ? "minmax(0, 1fr) 240px" : "1fr", gap: 16 }}>
      <div>
        <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 10, flexWrap: "wrap" }}>
          {editing
            ? <span style={{ fontSize: 13, color: "#475467" }}>Drag the markers into place. Add the missing ones from the list on the right.</span>
            : <span style={{ fontSize: 13, color: "#475467" }}>A place turns <b style={{ color: "#D92D20" }}>red</b> for 2 minutes when someone enters it. Click a place to see its events.</span>}
          {canEdit && !editing && <button data-testid="plan-edit" style={{ ...S.btn("secondary"), marginLeft: "auto" }} onClick={() => { setEditing([...markers]); setOpen(null); }}>✎ Edit plan</button>}
          {editing && <div style={{ marginLeft: "auto", display: "flex", gap: 8 }}>
            <label style={{ ...S.btn("secondary"), display: "inline-block" }}>🖼 Change picture
              <input type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={e => { void upload(e.target.files?.[0]); e.target.value = ""; }} /></label>
            <button style={S.btn("secondary")} onClick={() => setEditing(null)}>Cancel</button>
            <button data-testid="plan-save" style={S.btn("primary")} onClick={() => void save()}>Save plan</button></div>}
        </div>
        <div ref={box} onPointerMove={e => { const d = drag.current; if (d === null || !editing) return; const p = point(e); setEditing(l => l!.map((m, i) => (i === d ? { ...m, ...p } : m))); }}
          onPointerUp={() => { drag.current = null; }} onClick={() => setOpen(null)}
          style={{ position: "relative", borderRadius: 14, overflow: "hidden", border: "1px solid #EAECF0", background: "#F9FAFB", userSelect: "none", touchAction: "none" }}>
          {image ? <img src={`/api/floorplan/image?v=${version}`} alt="Floor plan" draggable={false} style={{ width: "100%", display: "block" }} />
            : <div style={{ aspectRatio: "16 / 9", display: "grid", placeItems: "center", color: "#98A2B3" }}>Upload a plan picture</div>}
          {shown.filter(exists).map((m, i) => {
            const isCam = m.kind === "camera", cam = isCam ? camera(m.id) : undefined, z = !isCam ? zone(m.id) : undefined;
            const hot = !editing && alert(m), n = editing ? 0 : waiting(m).length;
            const color = isCam ? (cam?.running ? "#12B76A" : cam?.state === "failed" ? "#F04438" : "#98A2B3") : zoneColor(zones.findIndex(x => x.id === m.id));
            const idx = shown.indexOf(m);
            return (
              <div key={key(m)} data-testid="plan-marker" onPointerDown={e => { if (!editing) return; e.preventDefault(); drag.current = idx; try { (e.currentTarget.parentElement as HTMLElement).setPointerCapture(e.pointerId); } catch { /* keeps dragging inside the plan */ } }}
                onClick={e => { e.stopPropagation(); if (!editing) setOpen(o => (o === key(m) ? null : key(m))); }}
                style={{ position: "absolute", left: `${m.x * 100}%`, top: `${m.y * 100}%`, transform: "translate(-50%, -50%)", cursor: editing ? "grab" : "pointer", zIndex: open === key(m) ? 5 : hot ? 4 : 2 }}>
                <div style={{ display: "inline-flex", alignItems: "center", gap: 6, padding: isCam ? 0 : "4px 10px 4px 6px", borderRadius: 999, whiteSpace: "nowrap",
                  background: hot ? "#D92D20" : "white", color: hot ? "white" : "#101828", fontSize: 12, fontWeight: 700,
                  boxShadow: hot ? "0 0 0 6px rgba(217,45,32,.25), 0 4px 12px rgba(16,24,40,.25)" : "0 2px 8px rgba(16,24,40,.2)",
                  border: `2px solid ${hot ? "#D92D20" : color}`, animation: hot ? "nxplan 1.2s infinite" : undefined }}>
                  {isCam
                    ? <span style={{ width: 30, height: 30, borderRadius: 99, display: "grid", placeItems: "center", fontSize: 15 }}>📹</span>
                    : <><span style={{ width: 10, height: 10, borderRadius: 3, background: hot ? "white" : color }} />{z?.kind === "door" ? "🚪 " : ""}{z?.name}</>}
                </div>
                {isCam && <div style={{ position: "absolute", top: "100%", left: "50%", transform: "translateX(-50%)", marginTop: 2, fontSize: 11, fontWeight: 700,
                  background: "rgba(255,255,255,.9)", padding: "1px 6px", borderRadius: 6, whiteSpace: "nowrap", color: "#344054" }}>{cam?.name}</div>}
                {n > 0 && <span style={{ position: "absolute", top: -8, right: -8, minWidth: 18, height: 18, borderRadius: 99, background: "#D92D20", color: "white",
                  fontSize: 11, fontWeight: 800, display: "grid", placeItems: "center", padding: "0 4px", border: "2px solid white" }}>{n}</span>}
                {editing && <button type="button" aria-label={`Remove ${label(m)} from the plan`} onPointerDown={e => e.stopPropagation()}
                  onClick={e => { e.stopPropagation(); setEditing(l => l!.filter(x => key(x) !== key(m))); }}
                  style={{ position: "absolute", top: -9, left: -9, width: 18, height: 18, borderRadius: 99, border: "none", background: "#344054", color: "white", fontSize: 10, cursor: "pointer" }}>✕</button>}
                {open === key(m) && !editing && (
                  <div onClick={e => e.stopPropagation()} style={{ position: "absolute", top: "calc(100% + 18px)", left: "50%", transform: "translateX(-50%)", width: 250, background: "white",
                    borderRadius: 12, boxShadow: "0 12px 32px rgba(16,24,40,.25)", padding: 14, textAlign: "left", cursor: "default", zIndex: 10 }}>
                    <div style={{ fontWeight: 750 }}>{isCam ? "📹 " : z?.kind === "door" ? "🚪 " : ""}{label(m)}</div>
                    <div style={{ fontSize: 12, color: "#667085", marginTop: 2 }}>{isCam ? (cam?.running ? "Watching" : cam?.state === "failed" ? "Problem" : "Off") : z?.kind === "door" ? "Door" : "Area"}
                      {" · "}{related(m).length} event{related(m).length === 1 ? "" : "s"} · {n} waiting</div>
                    {(() => { const last = [...related(m)].sort((a, b) => b.timestamp.localeCompare(a.timestamp))[0]; return last
                      ? <div style={{ fontSize: 13, marginTop: 8 }}>Last: {last.timestamp.slice(11, 16)} · {last.recommendation}{last.status !== "resolved" ? " · waiting" : ""}</div> : null; })()}
                    <div style={{ display: "flex", gap: 6, marginTop: 10, flexWrap: "wrap" }}>
                      {(() => { const w = waiting(m).sort((a, b) => b.timestamp.localeCompare(a.timestamp))[0]; return w
                        ? <button style={{ ...S.btn("primary"), padding: "6px 10px", fontSize: 13 }} onClick={() => onOpenEvent(w.id)}>Review latest →</button> : null; })()}
                      {isCam && cam?.running && <button style={{ ...S.btn("secondary"), padding: "6px 10px", fontSize: 13 }} onClick={onOpenLive}>Live view</button>}
                    </div>
                  </div>)}
              </div>);
          })}
          <style>{"@keyframes nxplan { 0%,100% { box-shadow: 0 0 0 6px rgba(217,45,32,.25), 0 4px 12px rgba(16,24,40,.25) } 50% { box-shadow: 0 0 0 14px rgba(217,45,32,.08), 0 4px 12px rgba(16,24,40,.25) } }"}</style>
        </div>
      </div>
      {editing && (
        <div style={{ display: "grid", gap: 8, alignContent: "start" }}>
          <div style={{ ...S.label }}>Not on the plan</div>
          {unplaced.length === 0 && <div style={{ fontSize: 13, color: "#667085" }}>Everything is placed.</div>}
          {unplaced.map(m => (
            <button key={key(m)} type="button" data-testid="plan-add" onClick={() => place(m)}
              style={{ ...S.btn("secondary"), textAlign: "left", display: "flex", alignItems: "center", gap: 8, padding: "8px 10px", fontSize: 13 }}>
              <span>{m.kind === "camera" ? "📹" : zone(m.id)?.kind === "door" ? "🚪" : "▱"}</span>
              <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{label(m)}</span>
              <span style={{ color: "#1570EF" }}>＋</span></button>))}
          <div style={{ fontSize: 12, color: "#667085" }}>Added markers appear in the middle of the plan: drag them to their place.</div>
          {markers.length > 0 && <button style={{ ...S.btn("secondary"), color: "#B42318", borderColor: "#FDA29B", marginTop: 8 }}
            onClick={() => void ask({ title: "Remove all markers?", text: "The plan picture stays; the cameras and zones are taken off it. Press Save plan to confirm.", ok: "Remove all", danger: true })
              .then(yes => yes && setEditing([]))}>Remove all markers</button>}
        </div>)}
    </div>
  );
}
