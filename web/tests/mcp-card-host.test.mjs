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

function mountCard(order) {
  const source = readFileSync(new URL("../mcp-apps/card.ts", import.meta.url), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const requests = [], buttons = [], listeners = {}, status = {};
  const createElement = tag => {
    const el = { childNodes: [], append(node) { this.childNodes.push(node); }, remove() {} };
    if (tag === "button") buttons.push(el);
    return el;
  };
  const main = { ...createElement("main"), before() {}, setAttribute() {}, removeAttribute() {},
    replaceChildren() { buttons.length = 0; this.childNodes = []; },
    querySelectorAll: () => buttons.filter(b => !b.disabled) };
  const addEventListener = (name, fn) => { listeners[name] = fn; };
  class CardHost {
    async connect(show) { show({ structuredContent: order }); }
    callServerTool(name, args) {
      return new Promise((resolve, reject) => requests.push({ name, args, resolve, reject }));
    }
  }
  runInNewContext(compiled, {
    exports: {}, window: { addEventListener }, crypto: { getRandomValues: b => b },
    document: { documentElement: {}, createElement, addEventListener, querySelector: s => s === "main" ? main : status },
    require: () => ({ CardHost, cardMsg: cn => cn, isCardEn: () => false, outcomeNotes: () => [],
      buildActionPreviewRows: () => [{ label: "目标", value: "one" }], extractPreparedPayload: () => ({}) }),
  });
  const settle = () => new Promise(resolve => setImmediate(resolve));
  return { requests, buttons, listeners, settle };
}

test("MCP order and archive cards page through the same filters without opening drafts", async () => {
  for (const scope of ["enterprise", undefined]) {
    const filters = { q: "DOC", kind: "issue", ...(scope && { scope, status: "active" }) };
    const page = { scope, filters, limit: 2, items: [{ subject: "DOC", can_open: false }] };
    const { buttons, requests, settle } = mountCard({ ...page, next_offset: 2 });
    assert.deepEqual(buttons.map(b => b.textContent), ["下一页"]);
    buttons[0].onclick();
    assert.equal(requests[0].name, scope ? "search_orders" : "search_archive");
    assert.deepEqual({ ...requests[0].args }, { ...filters, limit: 2, offset: 2 });
    requests[0].resolve({ structuredContent: { ...page, previous_offset: 0 } });
    await settle();
    assert.deepEqual(buttons.map(b => b.textContent), ["上一页"]);
    buttons[0].onclick();
    assert.deepEqual({ ...requests[1].args }, { ...filters, limit: 2, offset: 0 });
    requests[1].resolve({ structuredContent: { ...page, next_offset: 2 } });
    await settle();
  }
});

test("MCP confirmation owns the first click, blocks repeats and rechecks a lost reply without resending", async () => {
  const order = { kind: "issue", order_id: "one", revision: 7, steps: [],
    preview: { step: "record", preview_digest: "reviewed", prepared: { editable: [] } } };
  const { requests, buttons, listeners, settle } = mountCard(order);
  const submit = buttons.find(b => b.textContent === "确认执行");
  listeners.focus?.();
  submit.onclick();
  submit.onclick();
  assert.ok(buttons.every(b => b.disabled));
  assert.equal(submit.textContent, "正在提交…");
  assert.deepEqual(requests.map(r => r.name), ["app_confirm_action"]);
  assert.equal(requests[0].args.preview_digest, "reviewed");
  requests[0].reject(new Error("disconnected"));
  await settle();
  assert.equal(requests[1].name, "get_order");
  assert.ok(buttons.every(b => b.disabled));
  requests[1].reject(new Error("offline"));
  await settle();
  assert.deepEqual(buttons.map(b => b.textContent), ["重新查单"]);
  buttons[0].onclick();
  requests[2].resolve({ structuredContent: { ...order, revision: 8, preview: null } });
  await settle();
  assert.deepEqual(requests.map(r => r.name), ["app_confirm_action", "get_order", "get_order"]);
  assert.ok(buttons.some(b => b.textContent === "刷新进度"));
  assert.ok(!buttons.some(b => b.textContent === "确认执行"));
});
