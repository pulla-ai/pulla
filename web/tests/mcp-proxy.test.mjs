import assert from "node:assert/strict";
import { createServer } from "node:http";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createServer as createVite, loadConfigFromFile } from "vite";

async function listen(server) {
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  return "http://127.0.0.1:" + server.address().port;
}

test("the MCP development proxy preserves the browser origin for server validation", async (t) => {
  const api = createServer((req, res) => {
    res.end(JSON.stringify({ host: req.headers.host, origin: req.headers.origin }));
  });
  const target = await listen(api);
  t.after(() => new Promise((done) => api.close(done)));
  const path = fileURLToPath(new URL("../vite.config.ts", import.meta.url));
  const loaded = await loadConfigFromFile({ command: "serve", mode: "test" }, path);
  const rule = loaded.config.server.proxy["/mcp"];
  const proxy = { "/mcp": typeof rule === "string" ? target : { ...rule, target } };
  const vite = await createVite({
    configFile: false,
    logLevel: "silent",
    server: { middlewareMode: true, hmr: false, watch: null, proxy },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  t.after(() => vite.close());
  const frontend = createServer(vite.middlewares);
  const origin = await listen(frontend);
  t.after(() => new Promise((done) => frontend.close(done)));
  const res = await fetch(origin + "/mcp", { method: "POST", headers: { origin } });
  assert.deepEqual(await res.json(), { host: new URL(origin).host, origin });
});
