import { createRoot } from "react-dom/client";
import NexGuardDetector from "./NexGuardDetector";

// If the NexGuard server is running, use it (login + shared events). Otherwise run standalone.
fetch("/api/health")
  .then(r => (r.ok ? r.json() : null))
  .then(h => h?.service === "nexguard")
  .catch(() => false)
  .then(server => createRoot(document.getElementById("root")!).render(<NexGuardDetector server={!!server} />));
