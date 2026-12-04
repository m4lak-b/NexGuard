/** Decision History search and filters (pure, tested in tests/browserDetection.test.ts). */
import type { EntryEvent } from "./NexGuardDetector";
import { dateText } from "./workTime";

/** Decision History filters (all optional). */
export interface HistoryFilter {
  text: string; from: string; to: string; zone: string; camera: string; ai: string; final: string; officer: string;
  overridden: boolean; video: boolean;
}
export const NO_FILTER: HistoryFilter = { text: "", from: "", to: "", zone: "", camera: "", ai: "", final: "", officer: "", overridden: false, video: false };
export function filterHistory(events: EntryEvent[], f: HistoryFilter): EntryEvent[] {
  const words = f.text.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return events.filter(e => {
    const day = e.timestamp.slice(0, 10);
    if (f.from && day < f.from) return false;
    if (f.to && day > f.to) return false;
    if (f.zone && e.zoneName !== f.zone) return false;
    if (f.camera && (e.camera ?? "") !== f.camera) return false;
    if (f.ai && e.recommendation !== f.ai) return false;
    if (f.final && e.finalDecision !== f.final) return false;
    if (f.officer && e.reviewer !== f.officer) return false;
    if (f.overridden && (!e.finalDecision || e.finalDecision === e.recommendation)) return false;
    if (f.video && !e.clip) return false;
    if (words.length) {
      const hay = [e.id, e.zoneName, e.camera, e.reviewer, e.secondGuard, e.overrideReason, e.reason, e.recommendation, e.finalDecision, dateText(new Date(e.timestamp))]
        .filter(Boolean).join(" ").toLowerCase();
      if (!words.every(w => hay.includes(w))) return false;
    }
    return true;
  });
}
