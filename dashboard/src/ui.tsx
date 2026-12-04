/** Shared look of the NexGuard dashboard: style tokens, on/off switch and status chips. */
import type React from "react";

export const S = {
  page: { fontFamily: "-apple-system, BlinkMacSystemFont, \"SF Pro Text\", Inter, \"Segoe UI\", Roboto, sans-serif", color: "#101828",
    background: "radial-gradient(1200px 400px at 50% -120px, #E7EEF9, #F4F6FA 60%)", minHeight: "100vh", WebkitFontSmoothing: "antialiased" } as React.CSSProperties,
  header: { background: "linear-gradient(90deg, #0A1830, #102A52)", color: "white", padding: "10px 24px", display: "flex", alignItems: "center", gap: 16,
    position: "sticky", top: 0, zIndex: 40, boxShadow: "0 1px 0 rgba(255,255,255,.06), 0 6px 20px rgba(10,24,48,.18)" } as React.CSSProperties,
  nav: (active: boolean): React.CSSProperties => ({ background: active ? "rgba(255,255,255,.14)" : "transparent", color: active ? "white" : "rgba(255,255,255,.78)",
    border: "none", padding: "8px 12px", borderRadius: 10, cursor: "pointer", fontSize: 14, fontWeight: 600, whiteSpace: "nowrap",
    boxShadow: active ? "inset 0 0 0 1px rgba(255,255,255,.12)" : "none" }),
  main: { padding: "28px 24px", maxWidth: 1200, margin: "0 auto" } as React.CSSProperties,
  card: { background: "white", borderRadius: 16, padding: 24, border: "1px solid #EAECF0",
    boxShadow: "0 1px 2px rgba(16,24,40,.04), 0 8px 24px rgba(16,24,40,.04)", marginBottom: 20 } as React.CSSProperties,
  h2: { fontSize: 18, fontWeight: 750, margin: "0 0 14px", letterSpacing: "-.01em" } as React.CSSProperties,
  label: { fontSize: 12, fontWeight: 600, color: "#667085", textTransform: "uppercase", letterSpacing: ".05em" } as React.CSSProperties,
  input: { padding: "10px 12px", border: "1px solid #D0D5DD", borderRadius: 10, fontSize: 14, width: "100%", boxSizing: "border-box", background: "white" } as React.CSSProperties,
  btn: (kind: "primary" | "secondary" | "danger" = "primary"): React.CSSProperties => ({
    padding: "10px 18px", borderRadius: 10, fontSize: 14, fontWeight: 650, cursor: "pointer",
    border: kind === "secondary" ? "1px solid #D0D5DD" : "none",
    background: kind === "primary" ? "linear-gradient(180deg, #2E90FA, #1570EF)" : kind === "danger" ? "linear-gradient(180deg, #F04438, #D92D20)" : "white",
    color: kind === "secondary" ? "#344054" : "white",
    boxShadow: kind === "secondary" ? "0 1px 2px rgba(16,24,40,.05)" : "0 1px 2px rgba(16,24,40,.08), inset 0 1px 0 rgba(255,255,255,.15)",
  }),
  th: { textAlign: "left", fontSize: 11, fontWeight: 700, color: "#667085", padding: "11px 14px", borderBottom: "1px solid #EAECF0",
    textTransform: "uppercase", letterSpacing: ".05em", background: "#F9FAFB" } as React.CSSProperties,
  td: { padding: "14px", borderBottom: "1px solid #F2F4F7", fontSize: 14, verticalAlign: "middle" } as React.CSSProperties,
};

/** On/off switch (same look everywhere). */
export function Switch({ on, onChange, label, disabled, testId }: { on: boolean; onChange: () => void; label: string; disabled?: boolean; testId?: string }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} data-testid={testId} disabled={disabled} onClick={onChange}
      style={{ width: 46, height: 26, borderRadius: 999, border: "none", padding: 0, position: "relative", flexShrink: 0, cursor: disabled ? "not-allowed" : "pointer",
        background: on ? "linear-gradient(135deg, #12B76A, #039855)" : "#D0D5DD", boxShadow: on ? "0 0 0 4px rgba(18,183,106,.15)" : "none", transition: "background .2s, box-shadow .2s" }}>
      <span style={{ position: "absolute", top: 3, left: on ? 23 : 3, width: 20, height: 20, borderRadius: 99, background: "white",
        boxShadow: "0 1px 3px rgba(16,24,40,.25)", transition: "left .2s" }} />
    </button>
  );
}

/** A small coloured status chip: "● Connected". */
export function Chip({ tone, children }: { tone: "green" | "gray" | "orange" | "blue" | "red"; children: React.ReactNode }) {
  const c = { green: ["#ECFDF3", "#067647", "#12B76A"], gray: ["#F2F4F7", "#475467", "#98A2B3"], orange: ["#FFFAEB", "#B54708", "#F79009"], blue: ["#EFF8FF", "#175CD3", "#2E90FA"], red: ["#FEF3F2", "#B42318", "#F04438"] }[tone];
  return <span style={{ display: "inline-flex", alignItems: "center", gap: 6, background: c[0], color: c[1], fontSize: 12, fontWeight: 700,
    padding: "3px 10px", borderRadius: 999, whiteSpace: "nowrap" }}><span style={{ width: 7, height: 7, borderRadius: 99, background: c[2] }} />{children}</span>;
}
