import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";

// Reuse the committed avatar, Draco decoder, and circuit backdrop assets from
// the primary client so the Python Edition does not publish broken /models URLs.
const sharedPublicDir = fileURLToPath(new URL("../../client/public", import.meta.url));

export default defineConfig({
  envDir: "../..",
  publicDir: sharedPublicDir,
  plugins: [react()],
  server: {
    // Loopback only: the proxy below forwards to the Python agent, which has no
    // remote-user authentication. Set HANNAH_DEV_HOST to opt in to LAN access.
    host: process.env.HANNAH_DEV_HOST || "127.0.0.1",
    proxy: {
      // ws: the tool-approval channel is a WebSocket under /api/ws.
      "/api": { target: process.env.VITE_API_BASE_URL || "http://127.0.0.1:8000", ws: true },
    },
  },
  build: { sourcemap: false },
});
