import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import ts from "typescript";

test("MCP cards answer host pings and wait for the tool result after receiving input", async () => {
  const source = readFileSync(new URL("../mcp-apps/host.ts", import.meta.url), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const sent = [];
  const origin = "https://host.example";
  const parent = { postMessage: (message, target) => sent.push({ message, target }) };
  const exports = {};
  let listener;
  const win = { parent, setTimeout, addEventListener: (_, handler) => { listener = handler; } };
  runInNewContext(compiled, { exports, window: win, clearTimeout, document: { body: {} },
    ResizeObserver: class { observe() {} } });
  const receive = message => listener({ source: parent, origin, data: { jsonrpc: "2.0", ...message } });
  const states = [];
  const ready = new exports.CardHost().connect(r => states.push(r.structuredContent), () => states.push("loading"));
  assert.equal(sent[0].message.method, "ui/initialize");
  receive({ id: sent[0].message.id, result: {} });
  await ready;
  receive({ method: "ui/notifications/tool-input", params: { arguments: {} } });
  receive({ id: "probe", method: "ping" });
  assert.equal(sent.at(-1).target, origin);
  assert.deepEqual(JSON.parse(JSON.stringify(sent.at(-1).message)), { jsonrpc: "2.0", id: "probe", result: {} });
  assert.deepEqual(states, ["loading"]);
  receive({ method: "ui/notifications/tool-result", params: { structuredContent: { ready: true } } });
  assert.deepEqual(states, ["loading", { ready: true }]);
});
