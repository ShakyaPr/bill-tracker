import type { IncomingMessage, ServerResponse } from "node:http";
import { fileURLToPath } from "node:url";
import { resolve } from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv, type ProxyOptions } from "vite";

export default defineConfig(({ mode }) => {
  const workspace = fileURLToPath(new URL(".", import.meta.url));
  const env = loadEnv(mode, resolve(workspace, "../backend"), "BILL_INBOX_");
  const apiToken = env.BILL_INBOX_API_TOKEN;
  const target = env.BILL_INBOX_DASHBOARD_API_URL || "http://127.0.0.1:8001";
  const proxy: Record<string, ProxyOptions> = {
    "^/api/(bills(?:/[0-9]+)?|sync/status)(?:\\?|$)": {
      target,
      changeOrigin: true,
      rewrite: (path) => path.replace(/^\/api\//, "/v1/"),
      configure: (proxyServer) => {
        proxyServer.on("proxyReq", (outgoing) => {
          if (apiToken) outgoing.setHeader("Authorization", `Bearer ${apiToken}`);
        });
      },
    },
  };
  const apiGuard = (request: IncomingMessage, response: ServerResponse, next: () => void) => {
    if (request.url?.startsWith("/api/")) {
      response.setHeader("Cache-Control", "no-store");
      if (request.method !== "GET") {
        response.writeHead(405, { Allow: "GET" });
        response.end();
        return;
      }
    }
    next();
  };
  const local = { host: "127.0.0.1", strictPort: true, cors: false, proxy };
  return {
    plugins: [react(), {
      name: "local-dashboard-api",
      configureServer(server) { server.middlewares.use(apiGuard); },
      configurePreviewServer(server) { server.middlewares.use(apiGuard); },
    }],
    server: { ...local, port: 5173, fs: { allow: [workspace] } },
    preview: { ...local, port: 4173 },
  };
});
