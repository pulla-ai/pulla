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
  function render(raw_body, protocol_error = false) {
    const receipt = { receipt_id: "r", kind: "capture", http_status: 200, raw_body, protocol_error, files: [] };
    return renderToString(createSSRApp(Panel, { editable: true, step: { receipts: [receipt], expected_files: [] } }));
  }
  for (const raw of [{ isError: true, content: [{ text: "original" }] },
    { jsonrpc: "2.0", id: 4, error: { message: "original" } }]) {
    const html = await render(raw, true);
    assert.doesNotMatch(await render(raw), /class="http-warning"/);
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

test("W03 queued open survives card.id refresh and auto-submits when substantive content is unchanged", async t => {
  const { reactive, nextTick, createRenderer, h, ssrContextKey } = await import("vue");
  const { default: OpeningCard } = await vite.ssrLoadModule("/src/components/work/OpeningCard.vue");
  const { readFileSync } = await import("node:fs");
  const wbSource = readFileSync(new URL("../src/components/Workbench.vue", import.meta.url), "utf8");
  assert.doesNotMatch(wbSource, /:key="session\?\.work_card\?\.id/);

  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, init) => {
    const path = String(url);
    const body = init?.body ? JSON.parse(init.body) : undefined;
    calls.push({ path, body });
    if (path.includes("/api/work/templates")) {
      return Response.json({
        templates: [{ kind: "po", title: "采购单", domain: "proc", opening_fields: [{ name: "supplier", label: "供应商", type: "string", required: true }] }],
      });
    }
    if (path.includes("/api/work/open/options")) {
      return Response.json({
        type: "opening", kind: "po", intent: body.intent, scope: body.scope,
        route_type: "full", route_labels: { full: "标准流程" }, routes: { full: ["s1", "s2"] },
        goal: "full", steps: ["s1", "s2"], labels: { s1: "核价", s2: "下单" }, expected_files: {},
      });
    }
    if (path.includes("/api/work/open")) {
      return Response.json({ ok: true });
    }
    return Response.json({});
  });

  const noop = () => {};
  const makeNode = (tag) => ({ tag, children: [], parent: null });
  const { createApp } = createRenderer({
    patchProp: noop,
    insert: (el, parent) => { el.parent = parent; parent.children.push(el); },
    remove: (el) => { if (el.parent) el.parent.children = el.parent.children.filter(c => c !== el); },
    createElement: makeNode,
    createText: (text) => ({ text, parent: null }),
    createComment: (text) => ({ comment: text, parent: null }),
    setText: noop,
    setElementText: noop,
    parentNode: (node) => node.parent,
    nextSibling: () => null,
  });

  const card1 = {
    id: "card-v1", type: "opening", kind: "po", intent: "十月采购",
    scope: { supplier: "华东电子" }, route_type: "full", route_labels: { full: "标准流程" },
    routes: { full: ["s1", "s2"] }, goal: "full", steps: ["s1", "s2"], labels: { s1: "核价", s2: "下单" },
    expected_files: {},
  };
  const props = reactive({ sid: "sess-1", running: true, card: card1, modelConfigured: true });
  let form;
  const app = createApp({
    setup() {
      form = OpeningCard.setup(props, { emit: noop, expose: noop, attrs: {}, slots: {} });
      return () => h("div");
    },
  });
  app.provide(ssrContextKey, { modules: new Set() });
  app.mount(makeNode("root"));
  try {
    await new Promise(r => setTimeout(r, 180));
    await nextTick();

    // Click confirm while assistant is running -> queued.
    await form.act("open");
    assert.equal(form.queued.value, true);

    // Assistant refreshes card.id with identical substantive fields -> stays queued!
    props.card = { ...card1, id: "card-v2" };
    await nextTick();
    await new Promise(r => setTimeout(r, 180));
    await nextTick();
    assert.equal(form.queued.value, true);
    assert.equal(form.error.value, "");

    // Assistant finishes -> automatically submits /api/work/open with the NEW card-v2 id!
    props.running = false;
    await nextTick();
    await new Promise(r => setTimeout(r, 30));
    const openCall = calls.find(c => c.path.endsWith("/api/work/open"));
    assert.ok(openCall, "expected /api/work/open to be called automatically");
    assert.equal(openCall.body.card_id, "card-v2");
    assert.equal(form.queued.value, false);

    // Substantive change while queued cancels auto-open and reports what changed.
    props.running = true;
    await nextTick();
    await form.act("open");
    assert.equal(form.queued.value, true);
    props.card = { ...card1, id: "card-v3", intent: "十一月紧急采购" };
    await nextTick();
    await new Promise(r => setTimeout(r, 180));
    await nextTick();
    assert.equal(form.queued.value, false);
    assert.match(form.error.value, /本单意图|Order Intent/);

    // Attachment replacement (workspace_files), template version, or checkpoint changes also cancel queued open.
    const { buildOpeningSnapshot, diffOpeningSnapshots } = await vite.ssrLoadModule("/src/utils/openingQueue.ts");
    const baseInput = { kind: "po", intent: "十月采购", scope: { supplier: "华东电子" } };
    const baseCard = {
      ...card1, version: 1, visibility: "enterprise_archive",
      workspace_files: ["报价单A.xlsx"], confirm_steps: ["s1"], action_steps: ["s2"],
      capability_sources: [{ step: "s2", kind: "action", handler: "erp.po", system: "ERP", title: "创建采购单" }],
    };
    const snapA = buildOpeningSnapshot("sess-1", baseInput, true, baseCard, baseCard);
    const snapFileSwapped = buildOpeningSnapshot("sess-1", baseInput, true, baseCard, { ...baseCard, workspace_files: ["报价单B.xlsx"] });
    assert.deepEqual(diffOpeningSnapshots(snapA, snapFileSwapped), ["files"]);

    const snapVersionChanged = buildOpeningSnapshot("sess-1", baseInput, true, { ...baseCard, version: 2 }, { ...baseCard, version: 2 });
    assert.deepEqual(diffOpeningSnapshots(snapA, snapVersionChanged), ["version"]);

    const snapCheckpointsChanged = buildOpeningSnapshot("sess-1", baseInput, true, { ...baseCard, confirm_steps: ["s1", "s2"] }, baseCard);
    assert.deepEqual(diffOpeningSnapshots(snapA, snapCheckpointsChanged), ["checkpoints"]);

    const snapCaptureChanged = buildOpeningSnapshot("sess-1", baseInput, true, {
      ...baseCard,
      capability_sources: [
        ...baseCard.capability_sources,
        { step: "s1", kind: "capture", handler: "erp.quote", system: "ERP", title: "读取报价" },
      ],
    }, baseCard);
    assert.deepEqual(diffOpeningSnapshots(snapA, snapCaptureChanged), ["impact"]);
  } finally {
    app.unmount();
  }
});

test("W13 endpoint select always includes preview.goal when it is a valid route step outside preview.choices", async () => {
  const { buildGoalOptions } = await vite.ssrLoadModule("/src/utils/openingQueue.ts");
  const preview = {
    route_type: "full",
    routes: { full: ["collect", "verify", "post"] },
    steps: ["collect", "verify"],
    goal: "verify",
    choices: [{ value: "collect", label: "只到收件" }],
    labels: { collect: "收集材料", verify: "核对复算", post: "过账归档" },
  };
  const options = buildGoalOptions(preview);
  assert.deepEqual(options, [
    { value: "collect", label: "只到收件" },
    { value: "verify", label: "核对复算" },
  ]);
});

test("M04 structured preview paginates, scans full schema for sparse fields, and supports untruncated single-row JSON", async () => {
  const { inspectStructuredValue, sliceRecords, formatRawExcerpt, formatSingleRowJson } = await vite.ssrLoadModule("/src/utils/structuredPreview.ts");
  const { default: ActionComparison } = await vite.ssrLoadModule("/src/components/work/ActionComparison.vue");

  // 1,200 rows with 12 common columns plus a sparse 13th field only on row 900.
  const rows = Array.from({ length: 1200 }, (_, i) => {
    const base = {};
    for (let c = 0; c < 12; c++) base[`col_${c}`] = c === 0 ? `ITEM-${String(i + 1).padStart(4, "0")}` : `v${c}`;
    if (i === 899) base.sparse_audit_note = "SPECIAL-MARKER-ROW-900";
    return base;
  });
  const inspected = inspectStructuredValue(rows);
  assert.equal(inspected.kind, "records");
  assert.equal(inspected.total, 1200);
  assert.equal(inspected.columns.length, 12);
  assert.equal(inspected.totalColumns, 13);

  const p0 = sliceRecords(inspected, { page: 0, pageSize: 20 });
  assert.equal(p0.items.length, 20);
  assert.equal(p0.totalPages, 60);
  assert.equal(p0.items[0].index, 1);
  assert.equal(p0.items[0].extraFieldCount, 0);

  const filtered = sliceRecords(inspected, { query: "SPECIAL-MARKER-ROW-900", page: 0, pageSize: 20 });
  assert.equal(filtered.filteredTotal, 1);
  assert.equal(filtered.items[0].index, 900);
  assert.equal(filtered.items[0].extraFieldCount, 1);
  assert.match(formatSingleRowJson(filtered.items[0].raw), /"sparse_audit_note":\s*"SPECIAL-MARKER-ROW-900"/);

  const rawExcerpt = formatRawExcerpt(rows, 500);
  assert.equal(rawExcerpt.truncated, true);
  assert.match(rawExcerpt.text, /more items omitted/);

  const html = await renderToString(createSSRApp(ActionComparison, {
    preview: {
      target: { system: "ERP", identifier: "batch-write" },
      order_revision: 3,
      prepared: {
        summary: "拟批量提交 1,200 条记录",
        parameters: [{ name: "records", label: "批量明细", type: "json" }],
        after: { records: rows },
      },
      parameter_sources: { records: { origin: "proposal" } },
    },
  }));
  assert.match(html, /拟批量提交 1,200 条记录/);
  assert.match(html, /1200/);
  assert.match(html, /12 \/ 13/);
  assert.match(html, /ITEM-0001/);
  assert.doesNotMatch(html, /ITEM-1200/); // Paginated: row 1200 is not dumped in initial render
});

test("W16 one-time job status text is never contradictory while running or after completion", async () => {
  const { default: Jobs } = await vite.ssrLoadModule("/src/components/Jobs.vue");
  const form = await setupForm(Jobs, {});
  const runningOnce = {
    id: "j1", title: "一次任务", schedule: "at 2026-12-28 09:00", prompt: "hi",
    session_id: null, session_mode: "new", enabled: true, running: true,
    last_run_at: null, next_run_at: null, created_at: "2026-12-28T00:00:00Z",
  };
  assert.notEqual(form.nextRunText(runningOnce), form.jobStatusLabel({ ...runningOnce, enabled: false, running: false, last_run_at: null }));
  assert.match(form.jobStatusLabel(runningOnce), /执行中|Running/);
  assert.match(form.nextRunText(runningOnce), /执行中|Running/);

  const finishedOnce = { ...runningOnce, enabled: false, running: false, last_run_at: "2026-12-28T09:00:00Z" };
  assert.match(form.jobStatusLabel(finishedOnce), /已完成|Completed/);
  assert.match(form.nextRunText(finishedOnce), /无后续排期|no further runs/);
  assert.match(form.runStatusLabel({ status: "running" }), /执行中|Running/);
});
