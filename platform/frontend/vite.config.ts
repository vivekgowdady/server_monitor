import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const backend = process.env.PLATFORM_BACKEND_URL ?? "http://127.0.0.1:8100";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    // Listen on the network too, so agents on other machines (and WSL) can
    // download the installer. PLATFORM_HOST=127.0.0.1 keeps it local-only.
    host: process.env.PLATFORM_HOST ?? true,
    // Same origin for the browser → session cookie works without CORS.
    proxy: { "/api": { target: backend, changeOrigin: false } },
  },
});
