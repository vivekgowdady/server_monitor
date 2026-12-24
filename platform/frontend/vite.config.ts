import { existsSync } from "node:fs";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

const env = process.env;
const backend = env.PLATFORM_BACKEND_URL || `http://127.0.0.1:${env.PLATFORM_BACKEND_PORT || "8100"}`;

// Vite refuses requests whose Host isn't localhost or an IP ("Blocked request. This host is not
// allowed"). Allow the domain of PLATFORM_PUBLIC_URL plus PLATFORM_ALLOWED_HOSTS (comma-separated).
// PLATFORM_WEB_PORT: the number at the start of the value (stray pasted text after it is
// ignored); a value that isn't a port stops Vite rather than silently using 5173.
function webPort(): number {
  const raw = (env.PLATFORM_WEB_PORT || "").trim();
  if (!raw) return 5173;
  const port = Number(/^\d+/.exec(raw)?.[0]);
  if (!(port >= 1 && port <= 65535)) {
    throw new Error(`PLATFORM_WEB_PORT=${JSON.stringify(raw)} in .env is not a port number (1-65535).`);
  }
  return port;
}

function allowedHosts(): string[] {
  const hosts = (env.PLATFORM_ALLOWED_HOSTS || "").split(",").map((h) => h.trim()).filter(Boolean);
  try {
    if (env.PLATFORM_PUBLIC_URL) hosts.push(new URL(env.PLATFORM_PUBLIC_URL).hostname);
  } catch {
    /* not a URL: ignore */
  }
  return [...new Set(hosts)];
}

/** Vite serves files from public/ but not a folder's index.html: open the diagram editor at /diagram-editor/. */
const diagramEditor: Plugin = {
  name: "diagram-editor",
  configureServer(server) {
    server.middlewares.use((req, _res, next) => {
      if (req.url?.split("?")[0] === "/diagram-editor/" && existsSync("public/diagram-editor/index.html")) req.url = "/diagram-editor/index.html";
      next();
    });
  },
};

export default defineConfig({
  plugins: [react(), diagramEditor],
  server: {
    port: webPort(),
    strictPort: true,
    // Listen on the network too, so agents on other machines (and WSL) can
    // download the installer. PLATFORM_HOST=127.0.0.1 keeps it local-only.
    host: env.PLATFORM_HOST || true,
    allowedHosts: allowedHosts(),
    // Same origin for the browser → session cookie works without CORS.
    // The backend (uvicorn) trusts X-Forwarded-For from this proxy, so the proxy must set it to the real
    // peer: passing on what the browser sent would let anyone pick their IP (and dodge the IP allowlist
    // and sign-in rate limits). Behind a trusted reverse proxy (nginx…), set PLATFORM_TRUST_PROXY=1 to
    // keep that proxy's X-Forwarded-For instead.
    proxy: {
      "/api": {
        target: backend, changeOrigin: false,
        configure: (proxy) => proxy.on("proxyReq", (proxyReq, req) => {
          if (env.PLATFORM_TRUST_PROXY === "1" && req.headers["x-forwarded-for"]) return;
          const peer = (req.socket.remoteAddress || "").replace(/^::ffff:/, "");
          if (peer) proxyReq.setHeader("X-Forwarded-For", peer);
          else proxyReq.removeHeader("X-Forwarded-For");
        }),
      },
    },
  },
});
