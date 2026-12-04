/**
 * Restricted zones editor (Settings, admins): every zone on ONE camera picture, each in its own
 * colour (the same colours as the live camera view). Click a zone to select it, drag its corners,
 * drag inside it to move it, click a side's ＋ to add a corner, double-click a corner to remove it,
 * or draw a new shape point by point. The list on the right shows each zone's rules.
 * A zone is an AREA on the floor, or a DOOR: the 4 corners of a door frame (top of the door and the
 * threshold on the floor). People going through the door are reported, not people walking past it.
 * The camera picture is only kept while the page is open: it is never saved (not on the server,
 * not in the browser).
 */
import React, { useEffect, useRef, useState } from "react";
import { autoMirror, doorFrame } from "./browserDetection";
import { withAlpha, zoneColor } from "./zones";

export interface StudioZone {
  id: string; name: string; polygon: [number, number][]; permitted_hours: [string, string][];
  requires_access_record: boolean; animal_response: string; kind?: "area" | "door";
  work_time_allowed?: boolean;        // staff may be here during 👷 work time (default yes)
}
const isDoor = (z?: StudioZone) => z?.kind === "door";
type Pt = [number, number];

const W = 1000;                                   // picture width in drawing units
const OLD_PICTURE_KEY = "nexguard.zonePicture";     // pictures were remembered before: deleted
const r4 = (v: number) => Math.round(Math.min(1, Math.max(0, v)) * 10000) / 10000;
const btn = (kind: "primary" | "secondary" | "ghost" | "danger" = "secondary"): React.CSSProperties => ({
  padding: "8px 14px", borderRadius: 8, fontSize: 14, fontWeight: 600, cursor: "pointer",
  border: kind === "primary" ? "none" : kind === "danger" ? "1px solid #FDA29B" : "1px solid #D0D5DD",
  background: kind === "primary" ? "#1570EF" : kind === "ghost" ? "transparent" : "white",
  color: kind === "primary" ? "white" : kind === "danger" ? "#B42318" : "#344054",
});
const input: React.CSSProperties = { width: "100%", boxSizing: "border-box", padding: "9px 11px", border: "1px solid #D0D5DD", borderRadius: 8, fontSize: 14 };
const label: React.CSSProperties = { fontSize: 12, fontWeight: 600, color: "#475467", textTransform: "uppercase", letterSpacing: ".03em", marginBottom: 4 };

/** A picture from this computer's camera, mirrored like the live view when that camera is. */
async function cameraPicture(): Promise<string> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: "user" } });
  try {
    const track = stream.getVideoTracks()[0], label = track?.label ?? "";
    const saved = localStorage.getItem(`nexguard.mirror:${label}`);
    const mirror = saved ? saved === "on" : autoMirror(label, track?.getSettings().facingMode);
    const v = document.createElement("video");
    v.muted = true; v.playsInline = true; v.srcObject = stream;
    await v.play();
    await new Promise(r => setTimeout(r, 600));                     // let the camera adjust its exposure
    const c = document.createElement("canvas"); c.width = v.videoWidth; c.height = v.videoHeight;
    const ctx = c.getContext("2d")!;
    if (mirror) { ctx.translate(c.width, 0); ctx.scale(-1, 1); }
    ctx.drawImage(v, 0, 0);
    return c.toDataURL("image/jpeg", 0.85);
  } finally { stream.getTracks().forEach(t => t.stop()); }
}

export default function ZonesStudio({ zones, onChange, isValid }: {
  zones: StudioZone[]; onChange: (zones: StudioZone[]) => void; isValid: (poly: Pt[]) => boolean;
}) {
  const [selected, setSelected] = useState(0);
  const [picture, setPicture] = useState<string | undefined>();     // in memory only, gone when leaving Settings
  useEffect(() => { localStorage.removeItem(OLD_PICTURE_KEY); }, []);
  const [aspect, setAspect] = useState(16 / 9);
  const [drawing, setDrawing] = useState<Pt[] | null>(null);
  const [hint, setHint] = useState("");
  const [busy, setBusy] = useState(false);
  const svgRef = useRef<SVGSVGElement>(null);
  const drag = useRef<{ kind: "corner" | "move"; index: number; start: Pt; before: Pt[] } | null>(null);
  const H = W / aspect;
  const shownPicture = picture;
  const sel = zones[Math.min(selected, zones.length - 1)];
  const selIndex = Math.min(selected, zones.length - 1);

  useEffect(() => { if (selected >= zones.length) setSelected(Math.max(0, zones.length - 1)); }, [zones.length]);
  const update = (i: number, patch: Partial<StudioZone>) => onChange(zones.map((z, j) => (j === i ? { ...z, ...patch } : z)));
  const keepPicture = (url: string) => setPicture(url);
  const toPoint = (e: React.PointerEvent | React.MouseEvent): Pt => {
    const r = svgRef.current!.getBoundingClientRect();
    return [r4((e.clientX - r.left) / r.width), r4((e.clientY - r.top) / r.height)];
  };

  /* ---------- pointer: drag corners, move a zone, draw ---------- */
  const down = (e: React.PointerEvent, kind: "corner" | "move", index: number) => {
    if (drawing) return;
    e.stopPropagation(); e.preventDefault();
    svgRef.current!.setPointerCapture(e.pointerId);
    drag.current = { kind, index, start: toPoint(e), before: sel.polygon };
  };
  const move = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    const p = toPoint(e);
    if (d.kind === "corner") update(selIndex, { polygon: d.before.map((q, i) => (i === d.index ? p : q)) });
    else {
      const xs = d.before.map(q => q[0]), ys = d.before.map(q => q[1]);
      const dx = Math.min(1 - Math.max(...xs), Math.max(-Math.min(...xs), p[0] - d.start[0]));
      const dy = Math.min(1 - Math.max(...ys), Math.max(-Math.min(...ys), p[1] - d.start[1]));
      update(selIndex, { polygon: d.before.map(([x, y]) => [r4(x + dx), r4(y + dy)] as Pt) });
    }
  };
  const up = () => {
    const d = drag.current;
    drag.current = null;
    if (d && !isValid(zones[selIndex].polygon)) {                // sides crossing each other: undo
      update(selIndex, { polygon: d.before });
      setHint("That shape is not possible (its sides would cross). The corner went back.");
    }
  };
  const clickPicture = (e: React.MouseEvent) => {
    if (!drawing) return;
    const p = toPoint(e);
    if (isDoor(sel)) {                                            // a door: 4 clicks, then done
      const next = [...drawing, p];
      if (next.length < 4) { setDrawing(next); return; }
      if (!isValid(next)) { setHint("Those corners make a crossed shape. Click the door's 4 corners again, going round the frame."); setDrawing([]); return; }
      update(selIndex, { polygon: next }); setDrawing(null); setHint(""); return;
    }
    if (drawing.length >= 3) {                                    // click near the first point: close the shape
      const r = svgRef.current!.getBoundingClientRect(), [fx, fy] = drawing[0];
      if (Math.hypot((p[0] - fx) * r.width, (p[1] - fy) * r.height) < 14) return finishDrawing();
    }
    setDrawing([...drawing, p]);
  };
  const finishDrawing = () => {
    if (!drawing) return;
    if (!isValid(drawing)) { setHint("A zone needs at least 4 corners and its sides must not cross. Keep clicking, or start again."); return; }
    update(selIndex, { polygon: drawing }); setDrawing(null); setHint("");
  };
  const addCorner = (after: number) => {
    if (isDoor(sel)) return;
    const poly = sel.polygon, a = poly[after], b = poly[(after + 1) % poly.length];
    const next = [...poly.slice(0, after + 1), [r4((a[0] + b[0]) / 2), r4((a[1] + b[1]) / 2)] as Pt, ...poly.slice(after + 1)];
    update(selIndex, { polygon: next });
  };
  const removeCorner = (i: number) => {
    if (isDoor(sel)) { setHint("A door always has 4 corners: the top of the frame and the threshold on the floor."); return; }
    if (sel.polygon.length <= 4) { setHint("A zone keeps at least 4 corners."); return; }
    const next = sel.polygon.filter((_, j) => j !== i);
    if (isValid(next)) update(selIndex, { polygon: next }); else setHint("Removing that corner would make the sides cross.");
  };

  /* ---------- zones ---------- */
  const addZone = (kind: "area" | "door") => {
    const n = zones.length, off = (n % 4) * 0.06;
    const id = `${kind === "door" ? "door" : "zone"}-${Date.now().toString(36)}`;
    const polygon: Pt[] = kind === "door"
      ? [[0.42 + off, 0.22], [0.56 + off, 0.22], [0.56 + off, 0.78], [0.42 + off, 0.78]]
      : [[0.3 + off, 0.3 + off], [0.6 + off, 0.3 + off], [0.6 + off, 0.75 + off], [0.3 + off, 0.75 + off]];
    const doors = zones.filter(isDoor).length;
    onChange([...zones, { id, name: kind === "door" ? `Door ${doors + 1}` : `Zone ${n + 1 - doors}`, kind, polygon,
      permitted_hours: [["08:00", "18:00"]], requires_access_record: true, animal_response: "Notify" }]);
    setSelected(n); setDrawing(null);
    setHint(kind === "door"
      ? "New door added: drag its top corners to the top of the door frame and its bottom corners to the floor at the threshold."
      : "New zone added in the middle of the picture: drag its corners into place, or draw its shape.");
  };
  /** Area ↔ door. A door keeps 4 corners: an area with more becomes the box around it. */
  const setKind = (kind: "area" | "door") => {
    if ((sel.kind ?? "area") === kind) return;
    let polygon = sel.polygon;
    if (kind === "door" && polygon.length !== 4) {
      const xs = polygon.map(p => p[0]), ys = polygon.map(p => p[1]);
      const [x1, x2, y1, y2] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
      polygon = [[x1, y1], [x2, y1], [x2, y2], [x1, y2]];
    }
    update(selIndex, { kind, polygon }); setDrawing(null);
    setHint(kind === "door" ? "Now a door: put the top corners on the top of the door frame and the bottom corners on the floor at the threshold (thick line)." : "");
  };
  const removeZone = () => {
    if (zones.length <= 1) return;
    const name = sel.name;                        // nothing is lost until Save changes: no question asked
    onChange(zones.filter((_, j) => j !== selIndex)); setSelected(0); setDrawing(null);
    setHint(`“${name}” deleted. Press 💾 Save changes to apply it, or reload the page to keep it.`);
  };
  const takePicture = async () => {
    setBusy(true); setHint("");
    try { keepPicture(await cameraPicture()); setHint("Picture taken. Zones are drawn on it, as the camera sees the room."); }
    catch { setHint("The camera could not be used. Allow the camera for this site, or close other apps that use it."); }
    finally { setBusy(false); }
  };

  const pts = (poly: Pt[]) => poly.map(([x, y]) => `${x * W},${y * H}`).join(" ");
  const [from, to] = sel?.permitted_hours[0] ?? ["08:00", "18:00"];
  const allDay = sel && from === "00:00" && (to === "23:59" || to === "00:00");
  const ruleText = (z: StudioZone) => {
    const [a, b] = z.permitted_hours[0] ?? ["", ""];
    return `${z.permitted_hours.length ? (a === "00:00" && (b === "23:59" || b === "00:00") ? "Open all day" : `Open ${a}–${b}`) : "Never open"} · ${z.requires_access_record ? "badge required" : "no badge needed"}${z.work_time_allowed === false ? " · watched in work time" : ""}`;
  };

  return (
    <section data-testid="zones-studio" style={{ background: "white", borderRadius: 14, boxShadow: "0 1px 3px rgba(16,24,40,.1)", marginBottom: 20, overflow: "hidden" }}>
      <div style={{ padding: "18px 20px", borderBottom: "1px solid #EAECF0", display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <div style={{ fontSize: 26 }}>🗺️</div>
        <div style={{ flex: 1, minWidth: 240 }}>
          <div style={{ fontSize: 18, fontWeight: 800 }}>Restricted zones</div>
          <div style={{ fontSize: 13, color: "#475467" }}>All zones are watched at the same time (on the Cameras page, a camera can be limited to some of them). A person in two zones creates an event for each.</div>
        </div>
        <button style={btn()} disabled={busy} onClick={() => void takePicture()}>📷 {busy ? "Taking…" : "Take a picture with the camera"}</button>
        <label style={{ ...btn(), display: "inline-block" }}>🖼 Upload a picture
          <input type="file" accept="image/*" hidden onChange={e => { const f = e.target.files?.[0]; if (!f) return;
            const r = new FileReader(); r.onload = () => keepPicture(String(r.result)); r.readAsDataURL(f); e.target.value = ""; }} /></label>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1.7fr) minmax(280px, 1fr)", gap: 0 }}>
        {/* ---------- the picture with every zone ---------- */}
        <div style={{ padding: 20, borderRight: "1px solid #EAECF0" }}>
          <div style={{ position: "relative", borderRadius: 12, overflow: "hidden", background: "#101828", userSelect: "none" }}>
            {shownPicture
              ? <img src={shownPicture} alt="Camera view" onLoad={e => { const i = e.currentTarget; if (i.naturalWidth) setAspect(i.naturalWidth / i.naturalHeight); }}
                  style={{ width: "100%", display: "block" }} />
              : <div style={{ aspectRatio: "16/9", display: "grid", placeItems: "center", color: "#98A2B3", fontSize: 14, textAlign: "center", padding: 20 }}>
                  Take a picture with the camera (or upload one) to place the zones on what the camera sees.<br />The picture is not saved.</div>}
            <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" data-testid="zone-canvas"
              onPointerMove={move} onPointerUp={up} onPointerCancel={up} onClick={clickPicture}
              style={{ position: "absolute", inset: 0, width: "100%", height: "100%", cursor: drawing ? "crosshair" : "default", touchAction: "none" }}>
              {zones.map((z, i) => {
                const color = zoneColor(i), on = i === selIndex && !drawing;
                const xs = z.polygon.map(p => p[0] * W), ys = z.polygon.map(p => p[1] * H);
                return <g key={z.id + i} opacity={drawing && i === selIndex ? 0.25 : 1}>
                  <polygon points={pts(z.polygon)} fill={withAlpha(color, on ? 0.28 : 0.14)} stroke={color} strokeWidth={isDoor(z) ? 0 : on ? 4 : 2.5}
                    strokeDasharray={on ? undefined : "10 6"} style={{ cursor: on ? "move" : "pointer" }}
                    onPointerDown={e => (on ? down(e, "move", -1) : undefined)}
                    onClick={e => { if (drawing) return; e.stopPropagation(); setSelected(i); setHint(""); }} />
                  {isDoor(z) && z.polygon.length === 4 && (() => {      // door frame: posts and top, thick threshold
                    const [tl, tr, bl, br] = doorFrame(z.polygon).map(([x, y]) => [x * W, y * H]);
                    return <g style={{ pointerEvents: "none" }}>
                      <polyline points={[bl, tl, tr, br].map(p => p.join(",")).join(" ")} fill="none" stroke={color} strokeWidth={on ? 6 : 4} strokeLinejoin="round" />
                      <line x1={bl[0]} y1={bl[1]} x2={br[0]} y2={br[1]} stroke={color} strokeWidth={on ? 11 : 8} strokeLinecap="round" />
                      <line x1={bl[0]} y1={bl[1]} x2={br[0]} y2={br[1]} stroke="white" strokeWidth={2} strokeDasharray="8 8" opacity={0.8} />
                    </g>;
                  })()}
                  <g transform={`translate(${Math.min(...xs) + 6}, ${Math.min(...ys) + 6})`} style={{ pointerEvents: "none" }}>
                    <rect width={Math.max(60, (z.name.length + (isDoor(z) ? 3 : 0)) * 10 + 20)} height={26} rx={6} fill={color} />
                    <text x={10} y={18} fill="white" fontSize={15} fontWeight={700} fontFamily="sans-serif">{isDoor(z) ? `🚪 ${z.name}` : z.name}</text>
                  </g>
                </g>;
              })}
              {sel && !drawing && <g>
                {!isDoor(sel) && sel.polygon.map((a, i) => {                                   // ＋ on each side: add a corner
                  const b = sel.polygon[(i + 1) % sel.polygon.length], mx = (a[0] + b[0]) / 2 * W, my = (a[1] + b[1]) / 2 * H;
                  return <g key={`m${i}`} style={{ cursor: "copy" }} onClick={e => { e.stopPropagation(); addCorner(i); }}>
                    <circle cx={mx} cy={my} r={9} fill="white" stroke={zoneColor(selIndex)} strokeWidth={2} opacity={0.9} />
                    <text x={mx} y={my + 5} textAnchor="middle" fontSize={15} fontWeight={700} fill={zoneColor(selIndex)} fontFamily="sans-serif">+</text>
                  </g>;
                })}
                {sel.polygon.map(([x, y], i) => (
                  <circle key={`c${i}`} data-testid="zone-corner" cx={x * W} cy={y * H} r={11} fill={zoneColor(selIndex)} stroke="white" strokeWidth={3}
                    style={{ cursor: "grab" }} onPointerDown={e => down(e, "corner", i)} onDoubleClick={e => { e.stopPropagation(); removeCorner(i); }} />))}
              </g>}
              {drawing && <g style={{ pointerEvents: "none" }}>
                {drawing.length > 1 && <polyline points={pts(drawing)} fill={withAlpha(zoneColor(selIndex), 0.2)} stroke={zoneColor(selIndex)} strokeWidth={3} />}
                {drawing.map(([x, y], i) => <circle key={i} cx={x * W} cy={y * H} r={i === 0 ? 12 : 8} fill={i === 0 ? "white" : zoneColor(selIndex)} stroke={zoneColor(selIndex)} strokeWidth={3} />)}
              </g>}
            </svg>
          </div>
          {picture && <div style={{ marginTop: 8, fontSize: 12, color: "#667085", display: "flex", alignItems: "center", gap: 8 }}>
            This picture is only shown while you edit: it is not saved.
            <button type="button" data-testid="remove-picture" style={{ ...btn("ghost"), padding: "2px 8px", fontSize: 12, color: "#B42318" }}
              onClick={() => setPicture(undefined)}>✕ Remove picture</button></div>}
          <div style={{ marginTop: 10, fontSize: 13, color: hint ? "#B54708" : "#667085", minHeight: 18 }} role="status">
            {hint || (drawing
              ? (isDoor(sel) ? `Click the 4 corners of the door frame: the top two, then the two on the floor (${drawing.length} of 4).`
                : `Click each corner of “${sel.name}” on the picture (${drawing.length} so far). Click the first corner again, or press Finish, to close the shape.`)
              : isDoor(sel) ? "Door: top corners on the top of the door frame, bottom corners on the floor at the threshold (thick line). Drag inside to move it."
              : "Drag a corner to move it · drag inside the zone to move it all · ＋ adds a corner · double-click a corner to remove it.")}</div>
        </div>

        {/* ---------- zone list and the selected zone's rules ---------- */}
        <div style={{ padding: 20, display: "grid", gap: 16, alignContent: "start", background: "#FCFCFD" }}>
          <div style={{ display: "grid", gap: 8 }}>
            {zones.map((z, i) => {
              const on = i === selIndex, ok = isValid(z.polygon);
              return <button key={z.id + i} type="button" data-testid="zone-item" onClick={() => { setSelected(i); setDrawing(null); setHint(""); }}
                style={{ textAlign: "left", display: "flex", gap: 10, alignItems: "center", padding: "10px 12px", borderRadius: 10, cursor: "pointer",
                  border: `2px solid ${on ? zoneColor(i) : "#EAECF0"}`, background: on ? withAlpha(zoneColor(i), 0.06) : "white" }}>
                <span style={{ width: 22, height: 22, borderRadius: 6, background: zoneColor(i), flexShrink: 0, display: "grid", placeItems: "center", fontSize: 12 }}>{isDoor(z) ? "🚪" : ""}</span>
                <span style={{ flex: 1, minWidth: 0 }}>
                  <span style={{ display: "block", fontWeight: 700, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{z.name || "(no name)"}</span>
                  <span style={{ display: "block", fontSize: 12, color: ok ? "#667085" : "#B42318" }}>{ok ? `${isDoor(z) ? "Door" : "Area"} · ${ruleText(z)}` : "⚠ shape to fix"}</span>
                </span>
              </button>;
            })}
            <div style={{ display: "flex", gap: 8 }}>
              <button type="button" data-testid="add-zone" onClick={() => addZone("area")}
                style={{ ...btn(), flex: 1, borderStyle: "dashed", padding: "10px 12px", color: "#1570EF", borderColor: "#84CAFF" }}>＋ Add an area</button>
              <button type="button" data-testid="add-door" onClick={() => addZone("door")}
                style={{ ...btn(), flex: 1, borderStyle: "dashed", padding: "10px 12px", color: "#1570EF", borderColor: "#84CAFF" }}>🚪 Add a door</button>
            </div>
          </div>

          {sel && <div style={{ borderTop: "1px solid #EAECF0", paddingTop: 16, display: "grid", gap: 14 }}>
            <div>
              <div style={label}>Type</div>
              <div role="radiogroup" aria-label="Zone type" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6, background: "#F2F4F7", padding: 4, borderRadius: 10 }}>
                {([["area", "▱ Area", "on the floor"], ["door", "🚪 Door", "no one goes through"]] as const).map(([k, title, sub]) => {
                  const on = (sel.kind ?? "area") === k;
                  return <button key={k} type="button" role="radio" aria-checked={on} data-testid={`kind-${k}`} onClick={() => setKind(k)}
                    style={{ border: "none", borderRadius: 8, padding: "7px 8px", cursor: "pointer", textAlign: "center", fontFamily: "inherit",
                      background: on ? "white" : "transparent", boxShadow: on ? "0 1px 3px rgba(16,24,40,.12)" : "none", color: on ? "#101828" : "#667085" }}>
                    <span style={{ display: "block", fontSize: 14, fontWeight: 700 }}>{title}</span>
                    <span style={{ display: "block", fontSize: 11 }}>{sub}</span></button>;
                })}
              </div>
              <div style={{ fontSize: 12, color: "#667085", marginTop: 6 }}>{isDoor(sel)
                ? "Reported when someone goes through the door, not when they walk past in front of it."
                : "Reported when someone walks into the area."}</div>
            </div>
            <div>
              <div style={label}>Name</div>
              <input aria-label="Zone name" style={input} value={sel.name} maxLength={60} onChange={e => update(selIndex, { name: e.target.value })} />
            </div>
            <div>
              <div style={label}>Allowed hours</div>
              <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <input aria-label="Open from" type="time" style={{ ...input, width: 120 }} value={from} disabled={allDay}
                  onChange={e => update(selIndex, { permitted_hours: [[e.target.value, to]] })} />
                <span style={{ color: "#667085" }}>to</span>
                <input aria-label="Open until" type="time" style={{ ...input, width: 120 }} value={to} disabled={allDay}
                  onChange={e => update(selIndex, { permitted_hours: [[from, e.target.value]] })} />
              </div>
              <label style={{ display: "flex", gap: 8, alignItems: "center", fontSize: 13, marginTop: 8, color: "#475467" }}>
                <input type="checkbox" checked={!!allDay} onChange={e => update(selIndex, { permitted_hours: [e.target.checked ? ["00:00", "23:59"] : ["08:00", "18:00"]] })} />
                Open all day</label>
              <div style={{ fontSize: 12, color: "#667085", marginTop: 4 }}>Outside these hours, people seen here are reported (except during 👷 work time if staff are allowed below).</div>
            </div>
            <div>
              <div style={label}>Access</div>
              <button type="button" role="switch" aria-checked={sel.requires_access_record} data-testid="badge-switch"
                onClick={() => update(selIndex, { requires_access_record: !sel.requires_access_record })}
                style={{ display: "flex", alignItems: "center", gap: 10, background: "none", border: "none", padding: 0, cursor: "pointer", fontSize: 14, color: "#344054" }}>
                <span style={{ width: 40, height: 22, borderRadius: 999, background: sel.requires_access_record ? "#12B76A" : "#D0D5DD", position: "relative", transition: "background .15s" }}>
                  <span style={{ position: "absolute", top: 2, left: sel.requires_access_record ? 20 : 2, width: 18, height: 18, borderRadius: 99, background: "white", transition: "left .15s", boxShadow: "0 1px 2px rgba(0,0,0,.2)" }} />
                </span>
                {sel.requires_access_record ? "A valid badge is required" : "No badge needed during allowed hours"}
              </button>
            </div>
            <div>
              <div style={label}>👷 During work time</div>
              {(() => { const on = sel.work_time_allowed !== false; return (
                <button type="button" role="switch" aria-checked={on} data-testid="work-time-allowed-switch"
                  onClick={() => update(selIndex, { work_time_allowed: !on })}
                  style={{ display: "flex", alignItems: "center", gap: 10, background: "none", border: "none", padding: 0, cursor: "pointer", fontSize: 14, color: "#344054", textAlign: "left" }}>
                  <span style={{ width: 40, height: 22, borderRadius: 999, background: on ? "#12B76A" : "#D0D5DD", position: "relative", transition: "background .15s", flexShrink: 0 }}>
                    <span style={{ position: "absolute", top: 2, left: on ? 20 : 2, width: 18, height: 18, borderRadius: 99, background: "white", transition: "left .15s", boxShadow: "0 1px 2px rgba(0,0,0,.2)" }} />
                  </span>
                  {on ? "Staff may be here: no alerts during work time" : "Still watched during work time: everyone is reported as usual"}
                </button>); })()}
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {drawing
                ? <>{!isDoor(sel) && <button style={btn("primary")} onClick={finishDrawing} disabled={drawing.length < 4}>✓ Finish shape</button>}
                    <button style={btn()} onClick={() => { setDrawing(null); setHint(""); }}>Cancel</button></>
                : <button style={btn()} onClick={() => { setDrawing([]); setHint(""); }}>✏️ {isDoor(sel) ? "Draw the door again" : "Draw a new shape"}</button>}
              <button style={{ ...btn("danger"), marginLeft: "auto" }} disabled={zones.length <= 1 || !!drawing} onClick={removeZone}
                title={zones.length <= 1 ? "At least one zone is needed" : undefined}>🗑 Delete zone</button>
            </div>
            <div style={{ fontSize: 12, color: "#667085" }}>Changes are applied to every camera when you press 💾 Save changes at the top.</div>
          </div>}
        </div>
      </div>
    </section>
  );
}
