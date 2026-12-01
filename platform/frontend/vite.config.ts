import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const backend = process.env.PLATFORM_BACKEND_URL ?? "http://127.0.0.1:8100";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    // Same origin for the browser → session cookie works without CORS.
    proxy: { "/api": { target: backend, changeOrigin: false } },
  },
});
