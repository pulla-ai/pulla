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

test("2026-12-30v1 LampTrack: sticky 2-line clamp, same-step deduplication, archived cleanup, and pending-receipt consolidation", async () => {
  const { default: Track } = await vite.ssrLoadModule("/src/components/work/LampTrack.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const saved = locale.value;
  try {
    locale.value = "zh";

    // 1. Archived order: long sticky summary clamps to 2 lines, hides adjust-goal button, hides execution badges, deduplicates same-step summary, wraps archive chips.
    const longSummary = "2026-11 财务对账零差额，已生成 12 条明细差异核对表并正式关账归档，回执编号 CLOSE-202611-3142BF，经复核银行流水与发票台账金额一致。";
    const archivedOrder = {
      kind: "finance_reconciliation",
      order_id: "ord-arch-1",
      title: "财务对账与月结归档",
      intent: "2026-11 月结",
      revision: 6,
      goal_met: true,
      outcome: { original_count: 3, flags: [], child_flags: [] },
      result_summary: longSummary,
      result_summary_step: "post_close",
      can_write: true,
      can_approve: true,
      steps: [
        { id: "collect", label: "收集流水", state: "done", kind: "delivery", stoppable: false, needs_confirm: false, expected_files: [], files: [{ filename: "bank.csv", sha256: "a1" }] },
        {
          id: "post_close", label: "关账过账", state: "done", kind: "action", stoppable: true, needs_confirm: true,
          summary: longSummary, expected_files: [],
          files: [
            { filename: "close_receipt.json", original_filename: "close_receipt.json", sha256: "b1" },
            { filename: "close_receipt-2.json", original_filename: "close_receipt.json", sha256: "b2" },
          ],
          receipts: [],
        },
      ],
      closed_steps: [],
      not_reached_steps: [],
    };
    const archivedHtml = await renderToString(createSSRApp(Track, { order: archivedOrder }));
    assert.match(archivedHtml, /class="[^"]*(?:stage-text clamped|clamped stage-text)[^"]*"/);
    assert.match(archivedHtml, /展开/);
    assert.match(archivedHtml, /复制交接/);
    assert.doesNotMatch(archivedHtml, /提前收尾 \/ 调整范围/);
    assert.doesNotMatch(archivedHtml, /可在此收尾/);
    assert.match(archivedHtml, /archive-chip[^>]*>bank\.csv/);
    assert.match(archivedHtml, /首次回执/);
    assert.match(archivedHtml, /复查回执/);
    // Same-step conclusion should NOT be duplicated in .fact-md!
    assert.doesNotMatch(archivedHtml, /class="fact-md"/);

    // 2. Pending unadopted action receipt: unified status "回执待核对", dangerous repeat triggers folded into "更多操作", no misleading "还需添加 close_receipt.json".
    const pendingOrder = {
      kind: "finance_reconciliation",
      order_id: "ord-pend-1",
      title: "财务对账与月结归档",
      intent: "2026-11 月结",
      revision: 5,
      goal_met: false,
      can_write: true,
      can_approve: true,
      steps: [
        {
          id: "post_close", label: "关账过账", state: "todo", kind: "action",
          expected_files: ["close_receipt.json"], files: [],
          receipts: [{
            receipt_id: "rcpt_pending_1", kind: "action", handler: "starters.finance.post_month_close",
            capability_title: "关账过账", business_ref: "CLOSE-202611-3142BF",
            adopted: false, http_status: 200, raw_body: { close_id: "CLOSE-202611-3142BF" },
            files: [{ filename: "close_receipt.json", sha256: "c1" }],
          }],
        },
      ],
      closed_steps: [],
      not_reached_steps: [],
    };
    const pendingHtml = await renderToString(createSSRApp(Track, { order: pendingOrder, sid: "sess-1", running: true, modelConfigured: true }));
    assert.match(pendingHtml, /回执待核对/);
    assert.match(pendingHtml, /more-actions-fold/);
    assert.match(pendingHtml, /请先勾选上方要采纳的回执/);
    assert.doesNotMatch(pendingHtml, /还需添加 close_receipt\.json/);
  } finally {
    locale.value = saved;
  }
});

test("2026-12-30v1 ReceiptPanel uses business_ref title, puts adopted first, and groups stale receipts", async () => {
  const { default: Panel } = await vite.ssrLoadModule("/src/components/work/ReceiptPanel.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const saved = locale.value;
  try {
    locale.value = "zh";
    const step = {
      id: "post_close",
      label: "关账过账",
      expected_files: ["close_receipt.json"],
      files: [],
      receipts: [
        {
          receipt_id: "rcpt_old_1", kind: "action", handler: "starters.finance.post_month_close",
          capability_title: "starters.finance.post_month_close", business_ref: "CLOSE-OLD-001",
          adopted: false, stale_upstream: true, baseline_revision: 3, http_status: 200, raw_body: {}, files: [],
        },
        {
          receipt_id: "rcpt_adopted_2", kind: "action", handler: "starters.finance.post_month_close",
          capability_title: "关账过账", business_ref: "CLOSE-202611-3142BF",
          adopted: true, http_status: 200, raw_body: {}, files: [],
        },
      ],
    };
    const html = await renderToString(createSSRApp(Panel, { editable: false, step }));
    assert.match(html, /关账过账 · CLOSE-202611-3142BF/);
    assert.match(html, /class="older-group"/);
    assert.ok(html.indexOf("CLOSE-202611-3142BF") < html.indexOf("CLOSE-OLD-001"), "adopted receipt must render before stale older receipts");
  } finally {
    locale.value = saved;
  }
});

test("2026-12-30v1 ActionComparison renders Chinese parameter labels/enums and hides starters & r9 badge", async () => {
  const { default: ActionComparison } = await vite.ssrLoadModule("/src/components/work/ActionComparison.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const saved = locale.value;
  try {
    locale.value = "zh";
    const html = await renderToString(createSSRApp(ActionComparison, {
      preview: {
        target: { system: "starters", identifier: "2026-11" },
        order_revision: 9,
        prepared: {
          after: { entity: "华东子公司", period: "2026-11", period_status: "closed", summary: "对账无差异" },
        },
        parameter_sources: { entity: { origin: "scope" }, period_status: { origin: "const" } },
      },
    }));
    assert.match(html, /核算主体/);
    assert.match(html, /会计期间/);
    assert.match(html, /账期状态/);
    assert.match(html, /已关账/);
    assert.doesNotMatch(html, /class="rev-badge"/);
    assert.doesNotMatch(html, />starters</);
    assert.match(html, /查看原始参数/);
  } finally {
    locale.value = saved;
  }
});

test("2026-12-30v1 sheetTable preserves headers on search and splits highlight safely without v-html", async () => {
  const { prepareSheetTable, splitHighlight } = await vite.ssrLoadModule("/src/utils/sheetTable.ts");

  const initial = prepareSheetTable([["列A", "列B"], ["值1", "值2"]], [1, 2], ["列A", "列B"]);
  assert.deepEqual(initial.headers, ["列A", "列B"]);
  assert.deepEqual(initial.bodyRows, [["值1", "值2"]]);
  assert.deepEqual(initial.bodyRowNumbers, [2]);

  const searched = prepareSheetTable([["TX-20", "异常项"]], [21], ["流水号", "状态"]);
  assert.deepEqual(searched.headers, ["流水号", "状态"]);
  assert.deepEqual(searched.bodyRows, [["TX-20", "异常项"]]);
  assert.deepEqual(searched.bodyRowNumbers, [21]);

  const segs = splitHighlight("<script>Alert</script> 异常", "alert");
  assert.deepEqual(segs, [
    { text: "<script>", hit: false },
    { text: "Alert", hit: true },
    { text: "</script> 异常", hit: false },
  ]);
});

test("2026-12-30v1 VersionChanges humanizes route keys and renders clean before/after labels", async () => {
  const { default: VersionChanges } = await vite.ssrLoadModule("/src/components/work/VersionChanges.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const saved = locale.value;
  try {
    locale.value = "zh";
    const html = await renderToString(createSSRApp(VersionChanges, {
      version: 1,
      routeLabels: { full: "标准路线" },
      diff: {
        meta: [{ field: "routes.full.label", before: "标准路线", after: "完整路线" }],
        added: [],
        removed: [],
        order: [],
        changed: [],
        unchanged: 4,
      },
    }));
    assert.match(html, /路线「标准路线」· 名称/);
    assert.match(html, /旧：/);
    assert.match(html, /新：/);
  } finally {
    locale.value = saved;
  }
});

test("2026-12-30v1 review: historyActionLabel & historyIncludesStage preserve step name on skipped/closed archive", async () => {
  const { historyActionLabel, historyIncludesStage } = await vite.ssrLoadModule("/src/utils/evidence.ts");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const saved = locale.value;
  const labels = { n04: "调整计提", n05: "关账过账" };
  try {
    locale.value = "zh";
    const skippedArch = { action: "skipped", stage: "n04", goal_met: true, reason: "本月无需调整" };
    assert.equal(historyIncludesStage(skippedArch), true);
    assert.equal(historyActionLabel(skippedArch, labels), "跳过「调整计提」并归档 · 本月无需调整");

    const closedArch = { action: "step_closed", stage: "n05", goal_met: true };
    assert.equal(historyIncludesStage(closedArch), true);
    assert.equal(historyActionLabel(closedArch, labels), "从「关账过账」起提前收尾并归档");

    const doneArch = { action: "executed", stage: "n05", goal_met: true };
    assert.equal(historyIncludesStage(doneArch), true);
    assert.equal(historyActionLabel(doneArch, labels), "完成「关账过账」并归档");

    const nonArch = { action: "skipped", stage: "n04", goal_met: false };
    assert.equal(historyIncludesStage(nonArch), false);

    const unknownGoal = { action: "custom_archive", stage: "n05", goal_met: true };
    assert.equal(historyIncludesStage(unknownGoal), false);

    locale.value = "en";
    assert.equal(historyActionLabel(skippedArch, labels), "Skipped \"调整计提\" and archived · 本月无需调整");
    assert.equal(historyActionLabel(closedArch, labels), "Closed early from \"关账过账\" and archived");
  } finally {
    locale.value = saved;
  }
});

test("2026-12-30v1 review: auto_step relay splits model_note, SessionPane skip card guards & thead highlight", async () => {
  const { workZh } = await vite.ssrLoadModule("/src/i18n/locales/work.zh.ts");
  const { workEn } = await vite.ssrLoadModule("/src/i18n/locales/work.en.ts");
  assert.doesNotMatch(workZh["work.track.relayAutoStep"], /避免重复写入/);
  assert.match(workZh["work.track.relayAutoStepModelNote"], /避免重复写入/);
  assert.doesNotMatch(workEn["work.track.relayAutoStep"], /avoid duplicate writes/i);
  assert.match(workEn["work.track.relayAutoStepModelNote"], /avoid duplicate writes/i);

  const fs = await import("node:fs");
  const path = await import("node:path");
  const root = path.resolve(import.meta.dirname, "..");

  const sessionPane = fs.readFileSync(path.join(root, "src/components/SessionPane.vue"), "utf8");
  assert.match(sessionPane, /card\.revision !== order\.revision/);
  assert.match(sessionPane, /s\.id === card\.step && s\.state === "todo"/);
  assert.match(
    sessionPane,
    /await post\("\/api\/work\/open\/cancel"[\s\S]*?actionBusy\.value = false;[\s\S]*?relayWork/,
    "cancelSkipCard must release actionBusy before calling relayWork",
  );

  const filePreview = fs.readFileSync(path.join(root, "src/components/files/FilePreview.vue"), "utf8");
  assert.match(filePreview, /splitHighlight\(h, data\.find\)/);
  assert.match(filePreview, /files\.sessionFiles/);
  assert.doesNotMatch(filePreview, /files\.currentResultflow/);

  const artifactPreview = fs.readFileSync(path.join(root, "src/components/work/ArtifactPreview.vue"), "utf8");
  assert.match(artifactPreview, /splitHighlight\(h, tablePage\?\.find\)/);

  for (const rel of [
    "mcp-apps/order-card.html",
    "mcp-apps/template-card.html",
    "../src/pulla/mcp_server/assets/order-card.html",
    "../src/pulla/mcp_server/assets/template-card.html",
  ]) {
    const html = fs.readFileSync(path.join(root, rel), "utf8");
    assert.doesNotMatch(html, /工单/, `${rel} must not contain stale term 工单`);
    assert.match(html, /成果流/, `${rel} must use 成果流`);
  }
});
