/**
 * NexGuard's own question boxes and messages, instead of the browser's grey pop-ups
 * (window.confirm / alert). `ask` returns a promise (true = confirmed); `tell` shows a message at
 * the top of the page that closes by itself. <DialogHost /> is mounted once in the dashboard.
 */
import { useEffect, useState } from "react";

interface Question { title: string; text?: string; ok: string; cancel?: string; danger?: boolean; resolve: (yes: boolean) => void }
interface Message { id: number; text: string; kind: "error" | "info" }

let showQuestion: ((q: Question) => void) | null = null;
let showMessage: ((m: Message) => void) | null = null;
let nextId = 1;

export function ask(q: Omit<Question, "resolve">): Promise<boolean> {
  return new Promise(resolve => (showQuestion ? showQuestion({ ...q, resolve }) : resolve(true)));
}
export function tell(text: string, kind: "error" | "info" = "error") {
  showMessage?.({ id: nextId++, text, kind });
}

export function DialogHost() {
  const [q, setQ] = useState<Question | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  useEffect(() => {
    showQuestion = setQ;
    showMessage = m => {
      setMessages(prev => [...prev.filter(x => x.text !== m.text), m].slice(-3));
      setTimeout(() => setMessages(prev => prev.filter(x => x.id !== m.id)), m.kind === "error" ? 10000 : 6000);
    };
    return () => { showQuestion = null; showMessage = null; };
  }, []);
  useEffect(() => {
    if (!q) return;
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") answer(false); if (e.key === "Enter") answer(true); };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [q]);
  const answer = (yes: boolean) => { q?.resolve(yes); setQ(null); };
  return <>
    {q && (
      <div onClick={() => answer(false)} style={{ position: "fixed", inset: 0, background: "rgba(16,24,40,.45)", backdropFilter: "blur(2px)",
        display: "grid", placeItems: "center", zIndex: 100 }}>
        <div role="dialog" aria-modal="true" data-testid="ask" onClick={e => e.stopPropagation()}
          style={{ background: "white", borderRadius: 16, padding: 24, width: "min(440px, 90vw)", boxShadow: "0 20px 48px rgba(16,24,40,.3)" }}>
          <div style={{ display: "flex", gap: 12, alignItems: "flex-start" }}>
            <div style={{ width: 40, height: 40, borderRadius: 999, display: "grid", placeItems: "center", flexShrink: 0, fontSize: 20,
              background: q.danger ? "#FEE4E2" : "#EFF8FF" }}>{q.danger ? "⚠️" : "🛡️"}</div>
            <div>
              <div style={{ fontWeight: 800, fontSize: 17, color: "#101828" }}>{q.title}</div>
              {q.text && <div style={{ fontSize: 14, color: "#475467", marginTop: 6, lineHeight: 1.5 }}>{q.text}</div>}
            </div>
          </div>
          <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", marginTop: 22 }}>
            <button data-testid="ask-cancel" onClick={() => answer(false)} style={{ padding: "10px 18px", borderRadius: 8, fontSize: 14, fontWeight: 600,
              cursor: "pointer", border: "1px solid #D0D5DD", background: "white", color: "#344054" }}>{q.cancel ?? "Cancel"}</button>
            <button data-testid="ask-ok" autoFocus onClick={() => answer(true)} style={{ padding: "10px 18px", borderRadius: 8, fontSize: 14, fontWeight: 700,
              cursor: "pointer", border: "none", background: q.danger ? "#D92D20" : "#1570EF", color: "white" }}>{q.ok}</button>
          </div>
        </div>
      </div>)}
    {messages.length > 0 && (
      <div style={{ position: "fixed", top: 76, left: "50%", transform: "translateX(-50%)", zIndex: 110, display: "grid", gap: 8, width: "min(560px, 92vw)" }}>
        {messages.map(m => (
          <div key={m.id} role="alert" data-testid="message" style={{ display: "flex", gap: 10, alignItems: "flex-start", padding: "12px 14px", borderRadius: 12,
            background: m.kind === "error" ? "#FEF3F2" : "#ECFDF3", border: `1px solid ${m.kind === "error" ? "#FDA29B" : "#75E0A7"}`,
            color: m.kind === "error" ? "#B42318" : "#067647", fontSize: 14, boxShadow: "0 8px 24px rgba(16,24,40,.15)" }}>
            <span>{m.kind === "error" ? "⚠️" : "✅"}</span>
            <span style={{ flex: 1 }}>{m.text}</span>
            <button aria-label="Close" onClick={() => setMessages(prev => prev.filter(x => x.id !== m.id))}
              style={{ border: "none", background: "transparent", cursor: "pointer", color: "inherit", fontSize: 15 }}>✕</button>
          </div>))}
      </div>)}
  </>;
}
