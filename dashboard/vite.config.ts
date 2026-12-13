import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// During development the dashboard runs on Vite (port 5173) and forwards API
// calls to `resmgr serve` (port 8000). In production `resmgr serve` serves the
// built files from dashboard/dist itself, so everything is on one port.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://localhost:8000", changeOrigin: false },
    },
  },
  build: {
    outDir: "dist",
    chunkSizeWarningLimit: 6000, // Monaco is large; it is bundled so the dashboard works offline
  },
});
