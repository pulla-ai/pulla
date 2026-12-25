import { test, after } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "vite";
import DOMPurify from "dompurify";
import vue from "@vitejs/plugin-vue";
import { createSSRApp } from "vue";
import { renderToString } from "vue/server-renderer";

// The attachment preview imports the Markdown renderer, which normally registers a DOM hook.
DOMPurify.addHook = () => {};
Object.defineProperty(globalThis, "localStorage", { configurable: true, value: { getItem: () => null } });
const vite = await createServer({
  configFile: false, plugins: [vue()], appType: "custom",
  server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
after(() => vite.close());

async function setupForm(component, props) {
  let form;
  await renderToString(createSSRApp({
    props: component.props, emits: component.emits,
    setup(props, ctx) {
      form = component.setup(props, ctx);
      return () => null;
    },
  }, props));
  return form;
}

test("only one intact current read can be preselected, and HTTP errors open with the original response", async () => {
  const { default: Panel } = await vite.ssrLoadModule("/src/components/work/ReceiptPanel.vue");
  function render(fields) {
    const receipt = { receipt_id: "r", kind: "capture", http_status: 200, raw_body: "网关未转交", files: [], ...fields };
    return renderToString(createSSRApp(Panel, { editable: true, step: { receipts: [receipt], expected_files: [] } }));
  }
  assert.match(await render({}), /<input[^>]* checked/);
  for (const fields of [{http_status: 301}, {truncated: true}, {stale_upstream: true}, {kind: "action"}]) {
    assert.doesNotMatch(await render(fields), /<input[^>]* checked/);
  }
  const html = await render({ http_status: 503 });
  assert.doesNotMatch(html, /<input[^>]* checked/);
  assert.match(html, /class="http-warning"[^>]*>HTTP 503<\/span>[\s\S]*<details open[^>]*>[\s\S]*网关未转交/);
  const adopted = await render({ kind: "action", adopted: true, http_status: 503 });
  assert.match(adopted.split("</summary>")[0], /HTTP 503/);
  assert.doesNotMatch(html.split("</summary>")[0], /HTTP 503/);
  assert.match(await render({ related_request_id: "original-id" }), /related_request_id · original-id/);
});

test("MCP protocol errors show the original response for manual selection, ignoring nested business fields", async () => {
  const { default: Panel } = await vite.ssrLoadModule("/src/components/work/ReceiptPanel.vue");
  function render(raw_body) {
    const receipt = { receipt_id: "r", kind: "capture", http_status: 200, raw_body, files: [] };
    return renderToString(createSSRApp(Panel, { editable: true, step: { receipts: [receipt], expected_files: [] } }));
  }
  for (const raw of [{ isError: true, content: [{ text: "original" }] },
    { jsonrpc: "2.0", id: 4, error: { message: "original" } }]) {
    const html = await render(raw);
    assert.match(html, /<input[^>]*type="checkbox"/);
    assert.doesNotMatch(html, /<input[^>]* (checked|disabled)/);
    assert.match(html, /class="http-warning"[^>]*>MCP[^<]*<\/span>[\s\S]*<details open[^>]*>[\s\S]*original/);
  }
  const valid = await render({ isError: false, structuredContent: { ok: false, isError: true, status: "failed" } });
  assert.match(valid, /<input[^>]* checked/);
  assert.doesNotMatch(valid, /class="http-warning"/);
});

test("redo is available on the current step with a receipt, only for an approver", async () => {
  const { default: Track } = await vite.ssrLoadModule("/src/components/work/LampTrack.vue");
  function render(receipts, can_approve = true) {
    const step = { id: "check", label: "库存", state: "todo", kind: "capture", receipts, expected_files: [], files: [] };
    const order = { kind: "stock", order_id: "o", revision: 2, steps: [step], can_approve };
    return renderToString(createSSRApp(Track, { order }));
  }
  const receipts = [{ receipt_id: "r", kind: "capture", adopted: false, files: [] }];
  assert.match(await render(receipts), /<button[^>]*class="relight"/);
  assert.doesNotMatch(await render([]), /class="relight"/);
  assert.doesNotMatch(await render(receipts, false), /class="relight"/);
});

test("work status describes accepted receipts without claiming an external write succeeded", async () => {
  const { externalStateBadge } = await vite.ssrLoadModule("/src/utils/workStatus.ts");
  const { locale, t } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const saved = locale.value;
  try {
    locale.value = "zh";
    const work = { external_write_count: 1, last_external_write_at: "2026-01-01" };
    assert.equal(externalStateBadge(t, null, work).text, "已采纳外部写入回执 1 笔");
    assert.doesNotMatch(externalStateBadge(t, null, work, { started_at: "2026-01-02" }).text, /生效/);
    locale.value = "en";
    assert.match(externalStateBadge(t, null, work).text, /write receipts accepted · 1/);
  } finally {
    locale.value = saved;
  }
});

test("a failed step trial keeps its original MCP reply available after binding", async t => {
  const { default: Binding } = await vite.ssrLoadModule("/src/components/connectors/ConnectorBinding.vue");
  const reply = { isError: true, content: [{ type: "text", text: "original" }] };
  t.mock.method(globalThis, "fetch", async path => Response.json(String(path).endsWith("/binding")
    ? { spec: { connector_tool: "erp.query" } }
    : { passed: false, http_status: 200, result: reply }));
  const form = await setupForm(Binding, { manage: true, tid: "t", lamp: { id: "step" }, priorSlots: [],
    openingFields: [], persist: async () => "erp.query" });
  form.active.value = "erp";
  form.choose({ name: "erp.query", title: "查询", param_schema: [] });
  await form.bind(true);
  assert.match(form.error.value, /HTTP 200/);
  assert.deepEqual(form.failedTrial.value.result, reply);
});

test("CapabilityEditor preserves implicit MCP argument forwarding on a description-only edit", async t => {
  const { default: Editor } = await vite.ssrLoadModule("/src/components/connectors/CapabilityEditor.vue");
  const posted = [];
  t.mock.method(globalThis, "fetch", async (_, init) => {
    posted.push(JSON.parse(init.body));
    return Response.json(posted.at(-1));
  });
  for (const map of [undefined, {}, { code: "${id}" }]) {
    const existing = { name: "erp.read", kind: "capture", driver: "mcp_sealed", param_schema: [{ name: "id" }],
      spec: { service: "erp", capture: "lookup", mcp_arg_map: map } };
    const form = await setupForm(Editor, { system: { id: "s", slug: "erp" }, existing });
    form.draft.value.description = "帮助文案";
    await form.save(false);
    assert.equal(form.error.value, "");
    assert.equal(posted.at(-1).description, "帮助文案");
    assert.deepEqual(posted.at(-1).spec.mcp_arg_map, map?.code ? map : undefined);
  }
});

test("the selected capability owns both the manual fields and submitted values", async () => {
  const { default: Track } = await vite.ssrLoadModule("/src/components/work/LampTrack.vue");
  const params = name => ({ proposal_schema: [{ name, type: "string", required: true }] });
  const step = { id: "apply", state: "todo", kind: "action", action_params: params("first"), capabilities: [
    { handler: "send", kind: "action", action_params: params("first") },
    { handler: "lookup", kind: "capture", action_params: params("request_id") },
  ] };
  const form = await setupForm(Track, { order: { order_id: "o", revision: 2, steps: [step] } });
  form.ensureManualProposal(step).first = "原值";
  form.selectCapability(step, "lookup");
  form.ensureManualProposal(step).request_id = "原请求-123";
  assert.deepEqual(form.proposalFor(step), { proposal: { request_id: "原请求-123" } });
  form.selectCapability(step, "send");
  assert.deepEqual(form.proposalFor(step), { proposal: { first: "原值" } });
});

test("work order steps keep a single inline detail in a wide panel", async () => {
  const { default: Track } = await vite.ssrLoadModule("/src/components/work/LampTrack.vue");
  const step = { id: "analysis", label: "提交分析", description: "附上资源预估", kind: "delivery", state: "todo",
    expected_files: [], files: [], receipts: [] };
  const order = { kind: "research", order_id: "r", revision: 1, steps: [step] };
  const html = await renderToString(createSSRApp(Track, { order, expanded: true }));
  assert.match(html, /class="lamp-column"/);
  assert.equal(html.split("附上资源预估").length - 1, 1);
  assert.doesNotMatch(html, /run-inspector|split-wide/);
});
