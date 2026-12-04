/**
 * Video wall (Live Detection): one screen per camera watched by the NexGuard computer, with the
 * people boxes and zones drawn by its detector. The grid follows the number of cameras: 1 camera
 * fills the width, 2 sit side by side, 3–4 make a 2×2 grid, 5–9 a 3-column grid, more a 4-column
 * one. Click a screen to enlarge it. A screen turns red for a while after someone enters a zone.
 */
import { useEffect, useState } from "react";
import type { Camera, CamerasState } from "./Cameras";
import { tell } from "./dialogs";
import { S } from "./ui";

/** Columns for n screens: 1 → 1, 2 → 2, 3–4 → 2, 5–9 → 3, 10+ → 4. */
export function wallColumns(n: number) {
  return n <= 1 ? 1 : n <= 4 ? 2 : n <= 9 ? 3 : 4;
}
const ALERT_SECONDS = 20;            // red border after an entry
const STALE_SECONDS = 10;            // no new picture for this long: the camera does not answer

/** The camera's latest picture, fetched again as soon as the previous one arrived (≈5 per second). */
function useLivePicture(camId: string, on: boolean) {
  const [src, setSrc] = useState<string | null>(null);
  const [age, setAge] = useState<number | null>(null);
  useEffect(() => {
    if (!on) return;
    let stop = false, since = "0", url: string | null = null, timer = 0;
    const wait = (ms: number) => new Promise<void>(r => { timer = window.setTimeout(r, ms); });
    (async () => {
      while (!stop) {
        let pause = 200;
        try {
          const r = await fetch(`/api/cameras/${encodeURIComponent(camId)}/frame?since=${since}`, { cache: "no-store" });
          const a = r.headers.get("X-Frame-Age");
          if (a !== null) setAge(+a);
          if (r.status === 200) {
            since = r.headers.get("X-Frame-Time") ?? since;
            const next = URL.createObjectURL(await r.blob());
            if (stop) { URL.revokeObjectURL(next); break; }
            setSrc(next); setAge(0);
            if (url) { const old = url; window.setTimeout(() => URL.revokeObjectURL(old), 1000); }
            url = next; pause = 120;
          } else if (r.status === 204) pause = 250;
          else pause = 2000;
        } catch { pause = 2000; }
        if (document.hidden) pause = Math.max(pause, 2000);
        await wait(pause);
      }
    })();
    return () => { stop = true; window.clearTimeout(timer); if (url) URL.revokeObjectURL(url); };
  }, [camId, on]);
  return { src, age };
}

function Screen({ c, active, big, onToggle }: { c: Camera; active: boolean; big: boolean; onToggle: () => void }) {
  const { src, age } = useLivePicture(c.id, active && c.running);
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = window.setInterval(() => setNow(Date.now()), 1000); return () => window.clearInterval(t); }, []);
  const alert = !!c.last_event_at && (now - new Date(c.last_event_at).getTime()) / 1000 < ALERT_SECONDS;
  const stale = c.state === "running" && src !== null && age !== null && age > STALE_SECONDS;
  const state = c.state === "failed" ? ["PROBLEM", "#F04438"] : c.state === "starting" ? ["STARTING", "#2E90FA"] : ["LIVE", "#F04438"];
  return (
    <div data-testid="wall-screen" onClick={onToggle} title={big ? "Click to make it smaller" : "Click to enlarge"}
      style={{ position: "relative", aspectRatio: "16 / 9", background: "#0B1220", borderRadius: 14, overflow: "hidden", cursor: "zoom-in",
        gridColumn: big ? "1 / -1" : undefined, outline: alert ? "4px solid #F04438" : "1px solid rgba(255,255,255,.06)",
        boxShadow: alert ? "0 0 0 8px rgba(240,68,56,.18), 0 10px 30px rgba(16,24,40,.25)" : "0 6px 20px rgba(16,24,40,.18)", transition: "outline-color .3s" }}>
      {src && <img src={src} alt={`Live picture of ${c.name}`} draggable={false}
        style={{ position: "absolute", inset: 0, width: "100%", height: "100%", objectFit: "contain", opacity: stale ? 0.35 : 1 }} />}
      {(!src || stale || c.state === "failed") && (
        <div style={{ position: "absolute", inset: 0, display: "grid", placeItems: "center", alignContent: "center", gap: 8, color: "#98A2B3",
          textAlign: "center", padding: 20, fontSize: 14 }}>
          <div style={{ fontSize: 30 }}>{c.state === "failed" ? "⚠️" : stale ? "📡" : "⏳"}</div>
          <div style={{ color: c.state === "failed" ? "#FDA29B" : "#D0D5DD", fontWeight: 600, maxWidth: 420 }}>
            {c.state === "failed" ? (c.message ?? "The camera stopped.")
              : stale ? "No picture: the camera does not answer. NexGuard keeps trying."
              : c.state === "starting" ? "Starting… the first start can take a minute." : "Waiting for the first picture…"}</div>
        </div>)}
      {/* top: name and state */}
      <div style={{ position: "absolute", left: 0, right: 0, top: 0, padding: "10px 12px", display: "flex", alignItems: "center", gap: 10,
        background: "linear-gradient(180deg, rgba(10,18,32,.85), rgba(10,18,32,0))", color: "white", pointerEvents: "none" }}>
        <div style={{ minWidth: 0, flex: 1 }}>
          <div data-testid="wall-name" style={{ fontWeight: 750, fontSize: 15, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>📹 {c.name}</div>
          {c.location && <div style={{ fontSize: 12, opacity: .8, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>📍 {c.location}</div>}
        </div>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 11, fontWeight: 800, letterSpacing: ".08em", padding: "3px 9px",
          borderRadius: 999, background: "rgba(0,0,0,.45)", border: "1px solid rgba(255,255,255,.15)" }}>
          <span style={{ width: 8, height: 8, borderRadius: 99, background: state[1], animation: c.state === "running" ? "nxpulse 1.6s infinite" : undefined }} />{state[0]}</span>
      </div>
      {/* bottom: alert or counts */}
      <div style={{ position: "absolute", left: 0, right: 0, bottom: 0, padding: "8px 12px", display: "flex", alignItems: "center", gap: 10,
        background: "linear-gradient(0deg, rgba(10,18,32,.8), rgba(10,18,32,0))", color: "white", fontSize: 12, pointerEvents: "none" }}>
        {alert
          ? <span data-testid="wall-alert" style={{ background: "#D92D20", padding: "3px 10px", borderRadius: 999, fontWeight: 800 }}>🚨 Person entered a zone · {c.last_event_at?.slice(11, 16)}</span>
          : <span style={{ opacity: .85 }}>{c.events ?? 0} event{c.events === 1 ? "" : "s"} since {c.started_at?.slice(11, 16) ?? "start"}</span>}
        <span style={{ marginLeft: "auto", opacity: .7 }}>{big ? "⤡ smaller" : "⤢ enlarge"}</span>
      </div>
    </div>
  );
}

export default function VideoWall({ cams, active, onOpenCameras }: { cams: CamerasState; active: boolean; onOpenCameras: () => void }) {
  const [big, setBig] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const list = cams.list ?? [];
  const shown = list.filter(c => c.running || c.state === "failed");
  const off = list.filter(c => !shown.includes(c));
  useEffect(() => { if (big && !shown.some(c => c.id === big)) setBig(null); }, [shown.length, big]);
  if (!cams.list || cams.unavailable || list.length === 0) return null;
  const start = async (c: Camera) => {
    setBusy(c.id);
    const r = await fetch(`/api/cameras/${c.id}/start`, { method: "POST" }).catch(() => null);
    setBusy(null);
    if (!r?.ok) { const d = await r?.json().catch(() => ({})); tell(typeof d?.detail === "string" ? d.detail : "The camera could not be started."); }
    void cams.refresh();
  };
  const cols = wallColumns(shown.length);
  return (
    <section data-testid="video-wall" style={{ ...S.card, padding: 20 }}>
      <style>{"@keyframes nxpulse { 0%,100% { opacity: 1 } 50% { opacity: .35 } }"}</style>
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: shown.length ? 14 : 0 }}>
        <h2 style={{ ...S.h2, margin: 0 }}>Cameras</h2>
        <span style={{ fontSize: 13, color: "#667085" }}>{shown.length
          ? `${shown.length} screen${shown.length === 1 ? "" : "s"} · watched by NexGuard, also when this page is closed`
          : "No camera is being watched right now."}</span>
        {off.length > 0 && <div style={{ marginLeft: "auto", display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <span style={{ fontSize: 12, color: "#667085" }}>Off:</span>
          {off.map(c => cams.canControl
            ? <button key={c.id} data-testid="wall-start" disabled={busy === c.id} onClick={() => void start(c)}
                style={{ ...S.btn("secondary"), padding: "5px 10px", fontSize: 13 }}>▶ {c.name}</button>
            : <span key={c.id} style={{ fontSize: 13, padding: "4px 10px", borderRadius: 999, background: "#F2F4F7", color: "#475467" }}>{c.name}</span>)}
          <button onClick={onOpenCameras} style={{ ...S.btn("secondary"), padding: "5px 10px", fontSize: 13 }}>Manage cameras →</button>
        </div>}
      </div>
      {shown.length > 0 && (
        <div data-testid="wall-grid" style={{ display: "grid", gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`, gap: 12 }}>
          {shown.map(c => <Screen key={c.id} c={c} active={active} big={big === c.id} onToggle={() => setBig(b => (b === c.id ? null : c.id))} />)}
        </div>)}
    </section>
  );
}
