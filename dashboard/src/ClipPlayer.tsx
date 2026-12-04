/**
 * Plays an event's video clip (5 s before and 10 s after the entry) in Review Event: play/pause,
 * a timeline with the moment of the entry marked, slow motion, and a video download.
 */
import { useEffect, useRef, useState } from "react";
import { Clip, releaseClip, unpackClip } from "./clips";

const SPEEDS = [0.25, 0.5, 1, 2];

export default function ClipPlayer({ src, eventId }: { src: string; eventId: string }) {
  const [clip, setClip] = useState<Clip | null>(null);
  const [error, setError] = useState("");
  const [i, setI] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const timer = useRef(0);

  useEffect(() => {
    let alive = true, loaded: Clip | null = null;
    setClip(null); setError(""); setI(0); setPlaying(false);
    fetch(src, { cache: "no-store" })
      .then(r => (r.ok ? r.arrayBuffer() : Promise.reject(new Error(String(r.status)))))
      .then(buf => {
        loaded = unpackClip(buf);
        if (!alive) { releaseClip(loaded); return; }
        setClip(loaded); setI(Math.max(0, Math.min(loaded.entry, loaded.urls.length - 1) - 8)); setPlaying(true);   // start ≈1 s before the entry
      })
      .catch(() => alive && setError("The video clip could not be loaded."));
    return () => { alive = false; window.clearTimeout(timer.current); if (loaded) releaseClip(loaded); };
  }, [src]);

  useEffect(() => {                                   // next picture at the clip's own pace
    window.clearTimeout(timer.current);
    if (!clip || !playing) return;
    if (i >= clip.urls.length - 1) { setPlaying(false); return; }
    const gap = Math.max(0.02, clip.times[i + 1] - clip.times[i]);
    timer.current = window.setTimeout(() => setI(n => n + 1), (gap * 1000) / speed);
    return () => window.clearTimeout(timer.current);
  }, [clip, playing, i, speed]);

  if (error) return <div style={{ fontSize: 13, color: "#B42318" }}>{error}</div>;
  if (!clip) return <div style={{ aspectRatio: "16 / 9", background: "#101828", borderRadius: 12, display: "grid", placeItems: "center", color: "#98A2B3", fontSize: 14 }}>Loading the video clip…</div>;
  const n = clip.urls.length, t = clip.times[i] ?? 0;
  const atEntry = Math.abs(t) < 0.35;
  const toggle = () => { if (!playing && i >= n - 1) setI(0); setPlaying(p => !p); };
  return (
    <div data-testid="clip-player" style={{ display: "grid", gap: 8 }}>
      <div onClick={toggle} style={{ position: "relative", aspectRatio: "16 / 9", background: "#0B1220", borderRadius: 12, overflow: "hidden", cursor: "pointer",
        outline: atEntry ? "3px solid #F04438" : "none" }}>
        <img src={clip.urls[i]} alt="Event video" style={{ position: "absolute", inset: 0, width: "100%", height: "100%", objectFit: "contain" }} />
        <span style={{ position: "absolute", left: 10, top: 10, padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 800,
          background: atEntry ? "#D92D20" : "rgba(0,0,0,.6)", color: "white", fontVariantNumeric: "tabular-nums" }}>
          {atEntry ? "● ENTRY" : `${t < 0 ? "−" : "+"}${Math.abs(t).toFixed(1)} s ${t < 0 ? "before" : "after"} the entry`}</span>
        {!playing && <span style={{ position: "absolute", inset: 0, display: "grid", placeItems: "center" }}>
          <span style={{ width: 64, height: 64, borderRadius: 99, background: "rgba(0,0,0,.55)", color: "white", fontSize: 28, display: "grid", placeItems: "center" }}>▶</span></span>}
      </div>
      <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
        <button type="button" data-testid="clip-play" onClick={toggle} aria-label={playing ? "Pause" : "Play"}
          style={{ width: 36, height: 36, borderRadius: 99, border: "none", background: "#1570EF", color: "white", cursor: "pointer", fontSize: 14, flexShrink: 0 }}>
          {playing ? "❚❚" : "▶"}</button>
        <div style={{ position: "relative", flex: 1, display: "flex", alignItems: "center" }}>
          <input type="range" aria-label="Clip position" min={0} max={n - 1} value={i} onChange={e => { setPlaying(false); setI(+e.target.value); }}
            style={{ width: "100%", accentColor: "#1570EF" }} />
          <span title="Moment of the entry" style={{ position: "absolute", left: `calc(${(Math.min(clip.entry, n - 1) / Math.max(1, n - 1)) * 100}% - 1px)`,
            top: -6, width: 3, height: 10, background: "#D92D20", borderRadius: 2, pointerEvents: "none" }} />
        </div>
        <select aria-label="Speed" value={speed} onChange={e => setSpeed(+e.target.value)}
          style={{ padding: "6px 26px 6px 8px", borderRadius: 8, border: "1px solid #D0D5DD", fontSize: 13 }}>
          {SPEEDS.map(s => <option key={s} value={s}>{s === 1 ? "Normal" : `${s}×`}</option>)}
        </select>
        <a href={`${src}?format=mp4`} download={`NexGuard-${eventId}.mp4`} title="Download the clip as a video"
          style={{ fontSize: 13, fontWeight: 650, color: "#1570EF", textDecoration: "none", whiteSpace: "nowrap" }}>⬇ Video</a>
      </div>
      <div style={{ fontSize: 12, color: "#667085" }}>{clip.times[0] < 0 ? `${Math.round(-clip.times[0])} s before` : "From"} the entry to {Math.round(clip.times[n - 1])} s after · {n} pictures · the red mark is the moment of the entry</div>
    </div>
  );
}
