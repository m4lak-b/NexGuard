import react from "@vitejs/plugin-react";
// `npm run dev` forwards /api calls to the NexGuard server on port 8888
export default { plugins: [react()], server: { proxy: { "/api": "http://localhost:8888" } } };
