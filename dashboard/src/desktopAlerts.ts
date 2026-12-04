/**
 * Desktop alerts: a system notification (macOS Notification Centre, Windows Action Center) for new
 * events, escalations and reminders, so an officer working in another app or tab still sees them.
 * Shown only when the dashboard is not in front: on the page itself, the toasts do the job.
 * Browsers only allow them after the user clicked a button (the 🖥 button in the header).
 */
const KEY = "nexguard.desktop";

export const desktopSupported = () => typeof window !== "undefined" && "Notification" in window;
export const desktopPermission = (): NotificationPermission | "unsupported" =>
  desktopSupported() ? Notification.permission : "unsupported";
export const desktopOn = () => desktopPermission() === "granted" && localStorage.getItem(KEY) !== "off";

/** Asks the browser (must run from a click). Returns true when alerts are now on. */
export async function enableDesktop(): Promise<boolean> {
  if (!desktopSupported()) return false;
  let permission = Notification.permission;
  if (permission === "default") {
    // older Safari only has the callback form
    permission = await new Promise<NotificationPermission>(resolve => {
      const p = Notification.requestPermission(resolve);
      if (p && typeof p.then === "function") p.then(resolve, () => resolve("denied"));
    });
  }
  if (permission !== "granted") return false;
  localStorage.setItem(KEY, "on");
  return true;
}
export const disableDesktop = () => localStorage.setItem(KEY, "off");

/** `always`: also when the page is in front (the test message when alerts are switched on). */
export function desktopAlert(title: string, body: string, tag: string, onClick?: () => void, always = false) {
  if (!desktopOn() || (!always && document.visibilityState === "visible" && document.hasFocus())) return;
  try {
    const n = new Notification(title, { body, tag, requireInteraction: title.includes("Escalate") });
    n.onclick = () => { window.focus(); onClick?.(); n.close(); };
  } catch (err) { console.warn("Desktop alert not shown", err); }
}
