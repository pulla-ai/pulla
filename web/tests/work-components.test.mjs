import { test, after } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "vite";
import DOMPurify from "dompurify";
import vue from "@vitejs/plugin-vue";
import { createSSRApp, effectScope, nextTick, ref } from "vue";
import { renderToString } from "vue/server-renderer";

// The attachment preview imports the Markdown renderer, which normally registers a DOM hook.
DOMPurify.addHook = () => {};
DOMPurify.sanitize = (html) => html;
Object.defineProperty(globalThis, "localStorage", { configurable: true, value: { getItem: () => null } });
if (!globalThis.history) Object.defineProperty(globalThis, "history", { configurable: true, value: { state: {}, replaceState() {} } });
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

test("adoption always requires a selection, and HTTP errors open with the original response", async () => {
  const { default: Panel } = await vite.ssrLoadModule("/src/components/work/ReceiptPanel.vue");
  function render(fields) {
    const receipt = { receipt_id: "r", kind: "capture", http_status: 200, raw_body: "网关未转交", files: [], ...fields };
    return renderToString(createSSRApp(Panel, { editable: true, step: { receipts: [receipt], expected_files: [] } }));
  }
  assert.doesNotMatch(await render({}), /<input[^>]* checked/);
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
  assert.doesNotMatch(valid, /<input[^>]* checked/);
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
  assert.deepEqual(form.trialRecord.value.result, reply);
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
  assert.equal(form.activeCapability(step), null);
  assert.equal(form.activeParamsFor(step), null);
  form.selectCapability(step, "send");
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

test("2026-12-30v1 LampTrack: archived banner handoff, 3-line substantive clamp, and pending-receipt consolidation", async () => {
  const { default: Track } = await vite.ssrLoadModule("/src/components/work/LampTrack.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const saved = locale.value;
  try {
    locale.value = "zh";

    // 1. Archived order: no sticky stage-answer wall, handoff copy in green banner, hides adjust-goal & execution badges, clamps substantive step note, wraps archive chips.
    const longSummary = "2026-11 财务对账零差额，已生成 12 条明细差异核对表并正式关账归档，回执编号 CLOSE-202611-3142BF，经复核银行流水与发票台账金额一致，相关台账与审批附件已完整归档备查，可供后续审计抽查复核，本期发生额借贷平衡且期初未达账项已逐笔标注核销说明，财务负责人已确认。";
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
    assert.doesNotMatch(archivedHtml, /class="stage-answer"/);
    assert.match(archivedHtml, /btn-copy-handoff[\s\S]*复制交接/);
    assert.match(archivedHtml, /fact-md-clamped/);
    assert.match(archivedHtml, /展开全部说明/);
    assert.doesNotMatch(archivedHtml, /提前收尾 \/ 调整范围/);
    assert.doesNotMatch(archivedHtml, /可在此收尾/);
    assert.match(archivedHtml, /archive-chip[^>]*>bank\.csv/);
    assert.match(archivedHtml, /首次回执/);
    assert.match(archivedHtml, /复查回执/);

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
            capability_title: "关账过账",
            adopted: false, http_status: 200, raw_body: { close_id: "CLOSE-202611-3142BF" },
            files: [{ filename: "close_receipt.json", sha256: "c1" }],
          }],
        },
      ],
      closed_steps: [],
      not_reached_steps: [],
    };
    const pendingHtml = await renderToString(createSSRApp(Track, { order: pendingOrder, sid: "sess-1", running: false, modelConfigured: true }));
    assert.match(pendingHtml, /回执待核对/);
    assert.match(pendingHtml, /more-actions-fold/);
    assert.match(pendingHtml, /请先勾选上方要采纳的回执/);
    assert.doesNotMatch(pendingHtml, /还需添加 close_receipt\.json/);

    // When assistant is actively running, ReceiptPanel must hide contradictory selectToAdoptHint and show assistantReviewingHint.
    const pendingRunningHtml = await renderToString(createSSRApp(Track, { order: pendingOrder, sid: "sess-1", running: true, modelConfigured: true }));
    assert.doesNotMatch(pendingRunningHtml, /请先勾选上方要采纳的回执/);
    assert.match(pendingRunningHtml, /助手正在核对本步骤回执/);
  } finally {
    locale.value = saved;
  }
});

test("2026-12-30v1 ReceiptPanel uses humanCapTitle without guessed business_ref, puts adopted first, and groups stale receipts", async () => {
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
          capability_title: "starters.finance.post_month_close",
          adopted: false, stale_upstream: true, baseline_revision: 3, http_status: 200,
          raw_body: { code: "E403", message: "未创建", data: { approval_no: "AP-009" } }, files: [],
        },
        {
          receipt_id: "rcpt_adopted_2", kind: "action", handler: "starters.finance.post_month_close",
          capability_title: "关账过账",
          adopted: true, http_status: 200,
          raw_body: { code: "E403", message: "未创建", data: { approval_no: "AP-009" } }, files: [],
        },
      ],
    };
    const html = await renderToString(createSSRApp(Panel, { editable: false, step }));
    assert.match(html, /class="receipt-title"[^>]*>关账过账</);
    assert.doesNotMatch(html, /class="receipt-title"[^>]*>[^<]*(E403|AP-009)/);
    assert.match(html, /class="older-group"/);
    assert.ok(html.indexOf("rcpt_adopted_2") < html.indexOf("rcpt_old_1"), "adopted receipt must render before stale older receipts");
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

test("2026-12-31v1 quiet normal archive: originals at top, quiet endorsement, unified audit drawer, zero bare admin", async () => {
  const { default: Track } = await vite.ssrLoadModule("/src/components/work/LampTrack.vue");
  const { default: ReceiptPanel } = await vite.ssrLoadModule("/src/components/work/ReceiptPanel.vue");
  const { default: StepVerificationCard } = await vite.ssrLoadModule("/src/components/work/StepVerificationCard.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const saved = locale.value;
  const renderTrackWithSetup = (props, mutate) => renderToString(createSSRApp({
    ...Track,
    setup(p, ctx) {
      const state = Track.setup(p, ctx);
      mutate(state);
      return state;
    },
  }, props));
  try {
    locale.value = "zh";

    // StepVerificationCard translates bare "admin" to "管理员".
    const verifyHtml = await renderToString(createSSRApp(StepVerificationCard, {
      verification: {
        source: "manual_verification",
        has_api_receipt: false,
        verified_by: "admin",
        verified_at: "2026-12-31T02:13:03Z",
        note: "已核对后台关账单",
      },
    }));
    assert.match(verifyHtml, /管理员/);
    assert.doesNotMatch(verifyHtml, />admin</);

    // ReceiptPanel embedded mode omits outer <details><summary> wrapper to prevent double nesting.
    const rcptStep = {
      id: "post_close",
      label: "关账过账",
      expected_files: [],
      files: [],
      receipts: [{
        receipt_id: "rcpt_9afe5872",
        request_id: "44862b2b-18c3-4c8b-bf38-d275a5ebac3c",
        kind: "action",
        handler: "starters.finance.post_month_close",
        capability_title: "关账过账",
        adopted: true,
        http_status: 200,
        recorded_at: "2026-12-31T02:13:03Z",
        raw_body: { close_id: "CLOSE-202611-3142BF" },
        files: [],
      }],
    };
    const embeddedHtml = await renderToString(createSSRApp(ReceiptPanel, { step: rcptStep, editable: false, embedded: true }));
    assert.match(embeddedHtml, /receipts-embedded/);
    assert.doesNotMatch(embeddedHtml, /查看系统原始回执/);
    assert.match(embeddedHtml, /class="receipt-title"[^>]*>关账过账</);
    assert.doesNotMatch(embeddedHtml, /关账过账 · CLOSE-202611-3142BF/);
    assert.match(embeddedHtml, /rcpt_9afe5872/);

    const archivedOrder = {
      kind: "finance_reconciliation",
      order_id: "ord-20261231-clean",
      title: "财务对账与月结归档",
      subject: "办理华东智造科技有限公司 2026年11月财务月结对账",
      intent: "2026年11月财务月结对账",
      revision: 12,
      goal_met: true,
      outcome: { original_count: 2, flags: [], child_flags: [] },
      result_summary: "试算简报已出：调整后银行余额 2,865,200.50 与对账单一致。",
      result_summary_step: "trial",
      external_attempted: true,
      external_attempt_count: 1,
      external_receipt_count: 1,
      external_adopted_count: 1,
      external_unadopted_count: 0,
      can_write: true,
      can_approve: true,
      owner: "admin",
      steps: [
        {
          id: "baseline",
          label: "读取上期结转",
          description: "从财务系统读取上期结转基线数据",
          state: "done",
          kind: "capture",
          confirmed_by: "admin",
          captured_at: "2026-12-31T02:02:11Z",
          recorded_at: "2026-12-31T02:02:11Z",
          recorded_revision: 2,
          expected_files: [],
          files: [{ filename: "period_baseline.json", sha256: "base1" }],
          receipts: [],
        },
        {
          id: "post_close",
          label: "关账过账",
          description: "核对关账前后的账期与主体变更摘要，经财务负责人确认后正式写入月结封账回执。",
          state: "done",
          kind: "action",
          confirmed_by: "admin",
          confirmation_mode: "manual",
          write_count: 1,
          summary: "",
          receipt_summary: "已采纳「关账过账」回执",
          sent_at: "2026-12-31T02:13:02Z",
          executed_at: "2026-12-31T02:13:03Z",
          recorded_at: "2026-12-31T02:13:03Z",
          recorded_revision: 12,
          verification: {
            source: "external_api",
            has_api_receipt: true,
            request_id: "44862b2b-18c3-4c8b-bf38-d275a5ebac3c",
            external_ref: "CLOSE-202611-3142BF",
          },
          expected_files: [],
          files: [{ filename: "close_receipt.json", sha256: "close1" }],
          receipts: rcptStep.receipts,
        },
      ],
      closed_steps: [],
      not_reached_steps: [],
    };

    const html = await renderToString(createSSRApp(Track, { order: archivedOrder }));
    // Top bar: no sticky .stage-answer, no normal-state 1·1·1 counter, keeps archive toggle + copy handoff.
    assert.doesNotMatch(html, /class="stage-answer"/);
    assert.doesNotMatch(html, /external-exception-bar/);
    assert.doesNotMatch(html, /外部请求 1 · 已收回执 1 · 已采纳 1/);
    assert.match(html, /留档原件 · 2/);
    assert.match(html, /复制交接/);

    // Collapsed step 1: shows "1 份原件", hides SOP description & confirmation clutter.
    assert.match(html, /1 份原件/);
    assert.doesNotMatch(html, /从财务系统读取上期结转基线数据/);

    // Expanded step 2 (关账过账): protagonist originals + ref pill + quiet endorsement + drawer toggle; no SOP, no hollow summary, no UUID/times above files, no bare "admin".
    assert.match(html, /回执号 CLOSE-202611-3142BF/);
    assert.match(html, /close_receipt\.json/);
    assert.match(html, /管理员确认写入/);
    assert.match(html, /审计与系统回执/);
    assert.doesNotMatch(html, /核对关账前后的账期与主体变更摘要/);
    assert.doesNotMatch(html, /已采纳「关账过账」回执/);
    assert.doesNotMatch(html, /44862b2b-18c3-4c8b-bf38-d275a5ebac3c/);
    assert.doesNotMatch(html, /尝试发送|登记修订/);
    assert.doesNotMatch(html, /\badmin\b/);

    // Expanding "审计与系统回执" reveals UUID, revision, timestamps, embedded receipts (no double details), redo, history, and step requirements toggle.
    const drawerHtml = await renderTrackWithSetup({ order: archivedOrder }, (s) => {
      s.auditOpen.value.post_close = true;
    });
    assert.match(drawerHtml, /class="audit-drawer"/);
    assert.match(drawerHtml, /44862b2b-18c3-4c8b-bf38-d275a5ebac3c/);
    assert.match(drawerHtml, /#12/);
    assert.match(drawerHtml, /尝试发送/);
    assert.match(drawerHtml, /原件登记/);
    assert.match(drawerHtml, /rcpt_9afe5872/);
    assert.match(drawerHtml, /receipts-embedded/);
    assert.doesNotMatch(drawerHtml, /查看系统原始回执/);
    assert.match(drawerHtml, /重新办理/);
    assert.match(drawerHtml, /步骤历史/);
    assert.match(drawerHtml, /查看步骤要求/);
    assert.doesNotMatch(drawerHtml, /\badmin\b/);

    // Toggling "查看步骤要求" inside the audit drawer reveals the template SOP description.
    const reqHtml = await renderTrackWithSetup({ order: archivedOrder }, (s) => {
      s.auditOpen.value.post_close = true;
      s.reqOpen.value.post_close = true;
    });
    assert.match(reqHtml, /核对关账前后的账期与主体变更摘要/);

    // Read-only viewer mode keeps the clean 3-layer view and audit drawer, but hides "重新办理".
    const viewerDrawerHtml = await renderTrackWithSetup(
      { order: { ...archivedOrder, role: "viewer", can_write: false, can_approve: false } },
      (s) => { s.auditOpen.value.post_close = true; },
    );
    assert.match(viewerDrawerHtml, /44862b2b-18c3-4c8b-bf38-d275a5ebac3c/);
    assert.doesNotMatch(viewerDrawerHtml, /重新办理/);
    assert.doesNotMatch(viewerDrawerHtml, /\badmin\b/);
  } finally {
    locale.value = saved;
  }
});

test("2026-12-31v1 loud on exception: top alert & counters appear on anomalies, risk steps stay visible collapsed and above files", async () => {
  const { default: Track } = await vite.ssrLoadModule("/src/components/work/LampTrack.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const saved = locale.value;
  try {
    locale.value = "zh";

    const riskyOrder = {
      kind: "finance_reconciliation",
      order_id: "ord-20261231-risk",
      title: "财务对账与月结归档",
      intent: "2026年11月异常测试",
      revision: 9,
      goal_met: false,
      external_attempted: true,
      external_attempt_count: 2,
      external_receipt_count: 2,
      external_adopted_count: 1,
      external_unadopted_count: 1,
      can_write: true,
      can_approve: true,
      steps: [
        {
          id: "s_fallback",
          label: "试算简报",
          state: "done",
          kind: "action",
          is_fallback: true,
          expected_files: [],
          files: [{ filename: "fallback.md", sha256: "f1" }],
        },
        {
          id: "s_provisional",
          label: "银行流水",
          state: "done",
          kind: "delivery",
          evidence: { provisional: true, provisional_note: "缺少加盖公章扫描件" },
          expected_files: [],
          files: [{ filename: "bank.csv", sha256: "f2" }],
        },
        {
          id: "s_auto",
          label: "自动推送",
          state: "done",
          kind: "action",
          confirmed_by: "admin",
          confirmation_mode: "full_auto",
          write_count: 1,
          expected_files: [],
          files: [{ filename: "push.json", sha256: "f3" }],
        },
        {
          id: "s_modified_manual",
          label: "人工核实关账",
          state: "done",
          kind: "action",
          provenance: "manual_verified",
          receipt_modified: true,
          modification_note: "人工补录修正金额",
          verification: {
            source: "manual_verification",
            has_api_receipt: false,
            verified_by: "admin",
            note: "已登录后台核实",
          },
          expected_files: [],
          files: [{ filename: "manual_close.pdf", sha256: "f4" }],
        },
      ],
      closed_steps: [],
      not_reached_steps: [],
    };

    const html = await renderToString(createSSRApp(Track, { order: riskyOrder }));
    // Top exception bar is loud when external_unadopted_count > 0.
    assert.match(html, /external-exception-bar/);
    assert.match(html, /回执待核对/);
    assert.match(html, /外部请求 2 · 已收回执 2 · 已采纳 1/);

    // Collapsed risk steps still expose their risk pills clearly!
    assert.match(html, /含自述替代说明/);
    assert.match(html, /暂用待补/);
    assert.match(html, /全自动执行/);

    // Expanded last step (s_modified_manual) places manual verification + modified receipt callouts ABOVE deliverable file!
    assert.match(html, /人工核实结论/);
    assert.match(html, /回执被修改过/);
    assert.match(html, /人工补录修正金额/);
    assert.ok(
      html.indexOf("人工核实结论") < html.indexOf("manual_close.pdf"),
      "manual verification risk card must appear above deliverable file",
    );
    assert.ok(
      html.indexOf("回执被修改过") < html.indexOf("manual_close.pdf"),
      "modified receipt risk callout must appear above deliverable file",
    );
    assert.doesNotMatch(html, /\badmin\b/);

    // Frozen order also lights up top external exception bar & translates frozen.by "admin" -> "管理员".
    const frozenOrder = {
      ...riskyOrder,
      order_id: "ord-20261231-frozen",
      external_unadopted_count: 0,
      frozen: { step: "s_frozen", request: "req-frozen-1", by: "admin", confirmation_mode: "full_auto", message: "等待外部对账" },
      steps: [{
        id: "s_frozen", label: "关账过账", state: "pending", kind: "action",
        expected_files: [], files: [], receipts: [],
      }],
    };
    const frozenHtml = await renderToString(createSSRApp(Track, { order: frozenOrder }));
    assert.match(frozenHtml, /external-exception-bar/);
    assert.match(frozenHtml, /外部请求 2 · 已收回执 2 · 已采纳 1/);
    assert.match(frozenHtml, /管理员（全自动模式）已尝试发送/);
    assert.doesNotMatch(frozenHtml, /\badmin\b/);
  } finally {
    locale.value = saved;
  }
});

test("2026-12-31v2 LedgerPage: quiet list cards + 3-layer archive detail with audit drawer & loud risk callouts", async () => {
  const { default: LedgerPage } = await vite.ssrLoadModule("/src/components/work/LedgerPage.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const { createMemoryHistory, createRouter } = await import("vue-router");
  const saved = locale.value;
  async function renderLedger(mutate) {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/:pathMatch(.*)*", component: { render: () => null } }],
    });
    await router.push("/ledger?tab=mine");
    await router.isReady();
    const app = createSSRApp({
      ...LedgerPage,
      setup(p, ctx) {
        const state = LedgerPage.setup(p, ctx);
        mutate(state);
        return state;
      },
    });
    app.use(router);
    return renderToString(app);
  }
  try {
    locale.value = "zh";

    // 1. Ledger list cards: normal archived card hides 1·1·1 counter; exception card lights up alert!
    const listHtml = await renderLedger((s) => {
      s.scope.value = "mine";
      s.items.value = [
        {
          kind: "finance_reconciliation", order_id: "ord-normal-1", version: 1, owner: "admin",
          title: "财务对账与月结归档", intent: "正常月结", subject: "2026-11 正常月结",
          domain: "finance", status: "goal_met", updated: "2026-12-31T02:13:03Z",
          result_summary: "对账无差异已归档",
          last_source_at: "2026-12-31T02:13:03Z",
          external_attempt_count: 1, external_receipt_count: 1, external_adopted_count: 1, external_unadopted_count: 0,
          confirmed_by: "admin", confirmation_mode: "manual",
          lamps: [{ id: "post_close", label: "关账过账", kind: "action", state: "done" }],
        },
        {
          kind: "finance_reconciliation", order_id: "ord-alert-2", version: 1, owner: "admin",
          title: "财务对账与月结归档", intent: "异常月结", subject: "2026-11 待核对月结",
          domain: "finance", status: "in_progress", updated: "2026-12-31T02:20:00Z",
          external_attempt_count: 2, external_receipt_count: 2, external_adopted_count: 1, external_unadopted_count: 1,
          lamps: [{ id: "post_close", label: "关账过账", kind: "action", state: "todo" }],
        },
      ];
    });
    assert.doesNotMatch(listHtml, /外部请求 1 · 已收回执 1 · 已采纳 1/);
    assert.doesNotMatch(listHtml, /最近采纳的来源时间/);
    assert.match(listHtml, /card-external-alert/);
    assert.match(listHtml, /外部请求 2 · 已收回执 2 · 已采纳 1/);
    assert.doesNotMatch(listHtml, /\badmin\b/);

    // 2. Archive detail modal: clean 3-layer done step, no hollow summary, no repeated step label, UUID inside drawer, risk above files!
    const detailOrder = {
      kind: "finance_reconciliation", order_id: "ord-detail-1", title: "财务对账与月结归档",
      subject: "华东智造 2026-11 月结", intent: "2026-11 月结", owner: "admin",
      status: "goal_met", revision: 12, template_version: 1, goal_met: true, next: "",
      result_summary: "2026-11 账期已关账归档",
      external_attempted: true,
      steps: [
        {
          id: "post_close", label: "关账过账", description: "写入关账回执", state: "done", kind: "action",
          confirmed_by: "admin", confirmation_mode: "manual", write_count: 1,
          summary: "", receipt_summary: "已采纳「关账过账」回执",
          sent_at: "2026-12-31T02:13:02Z", executed_at: "2026-12-31T02:13:03Z",
          recorded_at: "2026-12-31T02:13:03Z", recorded_revision: 12,
          verification: {
            source: "external_api", has_api_receipt: true,
            request_id: "44862b2b-18c3-4c8b-bf38-d275a5ebac3c",
            external_ref: "CLOSE-202611-3142BF",
          },
          files: [{ filename: "close_receipt.json", sha256: "c1" }],
          receipts: [{
            receipt_id: "rcpt_9afe5872", request_id: "44862b2b-18c3-4c8b-bf38-d275a5ebac3c",
            kind: "action", handler: "starters.finance.post_month_close", capability_title: "关账过账",
            adopted: true, http_status: 200,
            raw_body: { close_id: "CLOSE-202611-3142BF" }, files: [],
          }],
          evidence: {},
        },
        {
          id: "risk_step", label: "人工补录", description: "核实", state: "done", kind: "action",
          provenance: "manual_verified", receipt_modified: true, modification_note: "人工修正",
          verification: { source: "manual_verification", has_api_receipt: false, verified_by: "admin", note: "后台已核实" },
          files: [{ filename: "manual_proof.pdf", sha256: "m1" }],
          receipts: [], evidence: {},
        },
      ],
      closed_steps: [], not_reached_steps: [],
    };
    const detailHtml = await renderLedger((s) => { s.detail.value = detailOrder; });
    assert.match(detailHtml, /回执号 CLOSE-202611-3142BF/);
    assert.match(detailHtml, /close_receipt\.json/);
    assert.match(detailHtml, /管理员确认写入/);
    assert.match(detailHtml, /审计与系统回执/);
    assert.doesNotMatch(detailHtml, /已采纳「关账过账」回执/);
    assert.doesNotMatch(detailHtml, /关账过账 · /);
    assert.doesNotMatch(detailHtml, /44862b2b-18c3-4c8b-bf38-d275a5ebac3c/);
    assert.doesNotMatch(detailHtml, /提交时摘要/);
    assert.doesNotMatch(detailHtml, /\badmin\b/);
    assert.ok(detailHtml.indexOf("回执被修改过") < detailHtml.indexOf("manual_proof.pdf"));
    assert.ok(detailHtml.indexOf("人工核实结论") < detailHtml.indexOf("manual_proof.pdf"));

    // Expanding audit drawer on post_close reveals UUID, revision, embedded receipt without double nesting.
    const drawerHtml = await renderLedger((s) => {
      s.detail.value = detailOrder;
      s.detailAuditOpen.value.post_close = true;
    });
    assert.match(drawerHtml, /44862b2b-18c3-4c8b-bf38-d275a5ebac3c/);
    assert.match(drawerHtml, /#12/);
    assert.match(drawerHtml, /receipts-embedded/);
    assert.doesNotMatch(drawerHtml, /查看系统原始回执/);
  } finally {
    locale.value = saved;
  }
});

test("2026-12-31v2 OpeningCard: single visibility note, hides single-route dropdowns & checkpoint disclaimer", async () => {
  const { default: OpeningCard } = await vite.ssrLoadModule("/src/components/work/OpeningCard.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const saved = locale.value;
  const renderOpening = (props, mutate = () => {}) => renderToString(createSSRApp({
    ...OpeningCard,
    setup(p, ctx) {
      const state = OpeningCard.setup(p, ctx);
      mutate(state);
      return state;
    },
  }, props));
  try {
    locale.value = "zh";
    const singleRouteCard = {
      id: "card-1", type: "opening", kind: "demo", intent: "单路线测试", scope: {},
      route_type: "default", route_labels: { default: "标准路线" }, routes: { default: ["s1", "s2"] },
      goal: "default", steps: ["s1", "s2"], labels: { s1: "收集材料", s2: "写入系统" },
      confirm_steps: ["s1"], action_steps: ["s2"], expected_files: {}, visibility: "enterprise_archive",
    };
    const html = await renderOpening(
      { sid: "s1", card: singleRouteCard, modelConfigured: true },
      (s) => { s.optionsLoading.value = false; },
    );
    // Visibility disclosure appears ONCE (no .opening-disclosure duplicate), detail hidden behind toggle.
    assert.doesNotMatch(html, /opening-disclosure/);
    assert.match(html, /企业归档 · 有模板使用权的成员可查看原件和来源对话全文/);
    assert.match(html, /查看归档说明/);
    assert.doesNotMatch(html, /删除会话会保留正文快照/);
    // Single route with no intermediate choices hides route/goal selects and checkpoint disclaimer.
    assert.doesNotMatch(html, /办理路线/);
    assert.doesNotMatch(html, /办理终点/);
    assert.doesNotMatch(html, /实际确认次数取决于执行模式/);
    // With model configured, uses compact checkbox instead of double radio .assist-toggle.
    assert.match(html, /发起后手动办理/);
    assert.doesNotMatch(html, /assist-toggle/);

    // Toggling scopeDetailOpen reveals the full disclosure cleanly.
    const expandedScopeHtml = await renderOpening(
      { sid: "s1", card: singleRouteCard, modelConfigured: true },
      (s) => { s.optionsLoading.value = false; s.scopeDetailOpen.value = true; },
    );
    assert.match(expandedScopeHtml, /删除会话会保留正文快照/);

    // Multi-route template with choices still renders both dropdowns.
    const multiRouteCard = {
      ...singleRouteCard,
      route_labels: { default: "完整路线", quick: "快捷路线" },
      routes: { default: ["s1", "s2"], quick: ["s1"] },
      choices: [{ value: "s1", label: "仅到收集材料" }],
    };
    const multiHtml = await renderOpening(
      { sid: "s1", card: multiRouteCard, modelConfigured: true },
      (s) => { s.optionsLoading.value = false; },
    );
    assert.match(multiHtml, /办理路线/);
    assert.match(multiHtml, /办理终点/);
  } finally {
    locale.value = saved;
  }
});

test("2026-12-31v2 CloudComputer, Jobs, SessionPane, Connectors, TemplateList, EnterprisePool & AppShell", async () => {
  const { default: CloudComputer } = await vite.ssrLoadModule("/src/components/CloudComputer.vue");
  const { default: Jobs } = await vite.ssrLoadModule("/src/components/Jobs.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const { readFileSync } = await import("node:fs");
  const path = await import("node:path");
  const root = path.resolve(import.meta.dirname, "..");
  const saved = locale.value;
  try {
    locale.value = "zh";

    // CloudComputer: hides developer paths & preinstalled packages by default, reveals them when drawer opens.
    const seedCloud = (s) => {
      s.data.value = {
        mode: "local", enabled: true, env: [],
        local: {
          state: "ready", platform: "darwin-arm64", python_version: "3.11.18",
          python_executable: "/opt/venv/bin/python", data_dir: "/tmp/pulla-data",
          disk: { total: { bytes: 1048576 }, shared: { files: 2, bytes: 1024 }, sessions_total: { count: 1, bytes: 2048 } },
        },
      };
      s.py.value = {
        running: true, python_version: "3.11.18", total_count: 2, user_count: 0,
        packages: [
          { name: "openpyxl", version: "3.1.5", user: false },
          { name: "pydantic", version: "2.10.0", user: false },
        ],
      };
    };
    const cloudDefaultHtml = await renderToString(createSSRApp({
      ...CloudComputer,
      setup(p, ctx) { const s = CloudComputer.setup(p, ctx); seedCloud(s); return s; },
    }));
    assert.match(cloudDefaultHtml, /我安装的扩展包/);
    assert.match(cloudDefaultHtml, /暂未额外安装扩展包/);
    assert.match(cloudDefaultHtml, /查看技术与预装环境详情/);
    assert.doesNotMatch(cloudDefaultHtml, /\/opt\/venv\/bin\/python/);
    assert.doesNotMatch(cloudDefaultHtml, /openpyxl/);

    const cloudOpenHtml = await renderToString(createSSRApp({
      ...CloudComputer,
      setup(p, ctx) { const s = CloudComputer.setup(p, ctx); seedCloud(s); s.techDetailsOpen.value = true; return s; },
    }));
    assert.match(cloudOpenHtml, /\/opt\/venv\/bin\/python/);
    assert.match(cloudOpenHtml, /\/tmp\/pulla-data/);
    assert.match(cloudOpenHtml, /openpyxl/);

    // Jobs: hides "下次运行：无后续排期" on completed once job, hides "上次运行：—" on never-run job.
    const jobsHtml = await renderToString(createSSRApp({
      ...Jobs,
      setup(p, ctx) {
        const s = Jobs.setup(p, ctx);
        s.jobs.value = [
          {
            id: "j-once-done", title: "一次性已完成", schedule: "at 2026-12-30 09:00", prompt: "ok",
            session_id: null, session_mode: "new", enabled: false, running: false,
            last_run_at: "2026-12-30T01:00:00Z", next_run_at: null, created_at: "2026-12-29T00:00:00Z",
          },
          {
            id: "j-repeat-fresh", title: "每日待跑", schedule: "0 9 * * *", prompt: "hi",
            session_id: null, session_mode: "new", enabled: true, running: false,
            last_run_at: null, next_run_at: "2027-01-01T01:00:00Z", created_at: "2026-12-30T00:00:00Z",
          },
        ];
        return s;
      },
    }));
    assert.doesNotMatch(jobsHtml, /无后续排期/);
    assert.doesNotMatch(jobsHtml, /上次运行：—/);

    // Source invariants for SessionPane, EnterpriseConnectors, TemplateList, EnterprisePool, AppShell.
    const sessionPane = readFileSync(path.join(root, "src/components/SessionPane.vue"), "utf8");
    assert.match(sessionPane, /if \(!badge \|\| badge\.cls === "safe"\) return null;/);
    assert.match(sessionPane, /const interruptExternalBadge = computed\([\s\S]*externalStateBadge\(/);
    assert.doesNotMatch(sessionPane, /chat\.permissionScopeHint/);
    assert.match(sessionPane, /v-if="card\.explicit_confirm"[\s\S]*chat\.explicitConfirmScopeHint/);

    const connectors = readFileSync(path.join(root, "src/components/connectors/EnterpriseConnectors.vue"), "utf8");
    assert.match(connectors, /v-if="system\.skip_tls_verify"[^>]*class="policy-pill warn"/);
    assert.doesNotMatch(connectors, /connector\.author\.tlsVerified/);

    const templateList = readFileSync(path.join(root, "src/components/templates/TemplateList.vue"), "utf8");
    assert.doesNotMatch(templateList, /class="template-structure"/);
    assert.match(templateList, /<MiniLampStrip :lamps="item\.lamps" :title="structureSummary\(item\)"/);

    const pool = readFileSync(path.join(root, "src/components/EnterprisePool.vue"), "utf8");
    assert.doesNotMatch(pool, /<div class="entity-meta">\s*<code>\{\{ item\.name \}\}<\/code>/);

    const appShell = readFileSync(path.join(root, "src/components/AppShell.vue"), "utf8");
    assert.doesNotMatch(appShell, /<span>\{\{ t\("notice\.keepOriginals"\) \}\}<\/span>/);
    assert.match(appShell, /:title="t\('notice\.keepOriginals'\)"/);
  } finally {
    locale.value = saved;
  }
});

test("2026-12-31v1 P1-3 & P2-1: stepBusinessRef uses only explicit external_ref and readonly action step is judged per-step", async () => {
  const {
    stepBusinessRef,
    isHistoricalReceipt,
    stepHasActionExecution,
    stepEndorsementText,
    stepConfirmLabel,
  } = await vite.ssrLoadModule("/src/utils/workStepDisplay.ts");
  const { default: Track } = await vite.ssrLoadModule("/src/components/work/LampTrack.vue");
  const { default: LedgerPage } = await vite.ssrLoadModule("/src/components/work/LedgerPage.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const { createMemoryHistory, createRouter } = await import("vue-router");
  const saved = locale.value;
  try {
    locale.value = "zh";

    // P1-3: stepBusinessRef ignores arbitrary receipt fields and only reads explicit verification.external_ref.
    assert.equal(
      stepBusinessRef({
        id: "s1", label: "外部审批", state: "done", kind: "action",
        receipts: [{ receipt_id: "r1", kind: "action", adopted: true, raw_body: { code: "E403", data: { approval_no: "AP-009" } } }],
      }),
      "",
    );
    assert.equal(
      stepBusinessRef({
        id: "s1", label: "外部审批", state: "done", kind: "action",
        verification: { source: "external_api", has_api_receipt: true, external_ref: "EXT-EXPLICIT-01" },
      }),
      "EXT-EXPLICIT-01",
    );

    // P2-1: Two-step Resultflow where step 1 executed an external write (so order.external_attempted = true),
    // while step 2 is kind="action" completed read-only (write_count=0 and only a kind="capture" receipt).
    const step1 = {
      id: "write_step",
      label: "发起入账",
      state: "done",
      kind: "action",
      confirmed_by: "admin",
      confirmation_mode: "manual",
      write_count: 1,
      expected_files: [],
      files: [{ filename: "voucher.json", sha256: "v1" }],
      receipts: [{ receipt_id: "r_write", kind: "action", handler: "erp.post", capability_title: "发起入账", adopted: true, http_status: 200, raw_body: {}, files: [] }],
    };
    const step2 = {
      id: "check_step",
      label: "复核余额",
      state: "done",
      kind: "action",
      confirmed_by: "admin",
      confirmation_mode: "manual",
      write_count: 0,
      expected_files: [],
      files: [{ filename: "balance.json", sha256: "b1" }],
      receipts: [{ receipt_id: "r_read", kind: "capture", handler: "erp.query", capability_title: "查询余额", adopted: true, http_status: 200, raw_body: {}, files: [] }],
      executions: [{ kind: "capture", request_id: "q1" }],
    };

    assert.equal(stepHasActionExecution(step1), true);
    assert.equal(stepHasActionExecution(step2), false);
    const previous = { kind: "action", stale_upstream: true, adopted: false };
    assert.equal(isHistoricalReceipt(previous), true);
    assert.equal(isHistoricalReceipt({ newer_receipt_id: "updated" }), true);
    assert.equal(stepHasActionExecution({ ...step2, receipts: [previous] }), false);
    assert.equal(isHistoricalReceipt({ ...previous, adopted: true }), false);
    assert.equal(stepHasActionExecution({ ...step2, receipts: [{ ...previous, adopted: true }] }), true);
    assert.doesNotMatch(stepConfirmLabel({ ...step2, provenance: "manual_verified" }), /只读完成/);
    assert.equal(stepConfirmLabel(step1), "管理员 逐次确认执行");
    assert.equal(stepConfirmLabel(step2), "已确认发起 · 只读完成（无外部写入）");
    assert.match(stepEndorsementText(step2), /只读完成（无外部写入）/);
    assert.doesNotMatch(stepEndorsementText(step2), /确认写入/);

    const twoStepOrder = {
      kind: "finance_two_step",
      order_id: "ord-p2-1",
      title: "两步成果流测试",
      subject: "两步成果流测试",
      intent: "第1步写入第2步只读",
      owner: "admin",
      status: "goal_met",
      revision: 4,
      template_version: 1,
      goal_met: true,
      next: "",
      external_attempted: true,
      can_write: true,
      can_approve: true,
      steps: [step1, step2],
      closed_steps: [],
      not_reached_steps: [],
    };

    // LampTrack defaults to expanding the last step (step2) and must display read-only completion!
    let setup;
    const trackHtml = await renderToString(createSSRApp({
      ...Track,
      setup(p, ctx) { setup = Track.setup(p, ctx); return setup; },
    }, { order: twoStepOrder }));
    assert.match(trackHtml, /只读完成（无外部写入）/);
    assert.deepEqual(setup.downstreamExecutedActions(step1.id), []);
    assert.equal(setup.hasPendingActionReceipt({ ...step2, state: "todo", receipts: [previous] }), false);
    assert.equal(setup.hasPendingActionReceipt({ ...step2, state: "todo", receipts: [{ ...previous, stale_upstream: false }] }), true);

    // LedgerPage detail renders both steps and must display read-only completion for step 2.
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/:pathMatch(.*)*", component: { render: () => null } }],
    });
    await router.push("/ledger?tab=mine");
    await router.isReady();
    const ledgerApp = createSSRApp({
      ...LedgerPage,
      setup(p, ctx) {
        const state = LedgerPage.setup(p, ctx);
        state.detail.value = twoStepOrder;
        return state;
      },
    });
    ledgerApp.use(router);
    const ledgerHtml = await renderToString(ledgerApp);
    assert.match(ledgerHtml, /只读完成（无外部写入）/);
    assert.match(ledgerHtml, /管理员确认写入/);
  } finally {
    locale.value = saved;
  }
});

test("2026-12-31v1 Polish: domain mappings zh/en parity and template tag deduplication", async () => {
  const { domainText, visibleTemplateTags } = await vite.ssrLoadModule("/src/workApi.ts");
  const { workZh } = await vite.ssrLoadModule("/src/i18n/locales/work.zh.ts");
  const { workEn } = await vite.ssrLoadModule("/src/i18n/locales/work.en.ts");
  const { default: TemplateList } = await vite.ssrLoadModule("/src/components/templates/TemplateList.vue");
  const { default: TemplatePreview } = await vite.ssrLoadModule("/src/components/work/TemplatePreview.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const saved = locale.value;
  try {
    // 100% key parity between zh and en domain locale entries.
    const zhDomainKeys = Object.keys(workZh).filter((k) => k.startsWith("work.domain.")).sort();
    const enDomainKeys = Object.keys(workEn).filter((k) => k.startsWith("work.domain.")).sort();
    assert.deepEqual(zhDomainKeys, enDomainKeys);

    locale.value = "zh";
    assert.equal(domainText("procurement"), "采购");
    assert.equal(domainText("Procurement"), "采购");
    assert.equal(domainText("constructor"), "constructor");
    assert.equal(domainText("supply-chain"), "供应链");
    assert.equal(domainText("sales"), "销售");
    assert.equal(domainText("logistics"), "物流");
    assert.equal(domainText("warehouse"), "仓储");
    assert.equal(domainText("product"), "产品");
    assert.equal(domainText("engineering"), "研发");
    assert.equal(domainText("compliance"), "合规");
    assert.equal(domainText("support"), "服务支持");

    assert.deepEqual(
      visibleTemplateTags("finance", ["财务", " 月结 ", "FINANCE", "月结", "对账", ""]),
      ["月结", "对账"],
    );
    assert.deepEqual(
      visibleTemplateTags("procurement", ["采购", "Procurement", "合同审批", "合同审批"]),
      ["合同审批"],
    );

    const { createMemoryHistory, createRouter } = await import("vue-router");
    const templateItem = {
      id: "tpl-proc-1",
      kind: "procurement_approval",
      title: "采购合同审批",
      domain: "procurement",
      version: 2,
      published_version: 2,
      tags: ["采购", "Procurement", "合同审批", "合同审批"],
      status: "published",
      description: "采购合同复核与审批归档",
      route_count: 1,
      lamps: [{ id: "s1", label: "拟定", kind: "delivery" }, { id: "s2", label: "审批", kind: "action" }],
    };
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/:pathMatch(.*)*", component: { render: () => null } }],
    });
    await router.push("/admin/templates");
    await router.isReady();
    const listApp = createSSRApp({
      ...TemplateList,
      setup(p, ctx) {
        const state = TemplateList.setup(p, ctx);
        state.items.value = [templateItem];
        return state;
      },
    });
    listApp.use(router);
    const listHtml = await renderToString(listApp);
    const cardHtml = listHtml.match(/<article class="entity-card"[\s\S]*?<\/article>/)?.[0] || "";
    assert.match(cardHtml, /class="domain-chip"[^>]*>采购</);
    assert.match(cardHtml, /class="pill"[^>]*>合同审批</);
    assert.doesNotMatch(cardHtml, />procurement</i);
    assert.equal((cardHtml.match(/>采购</g) || []).length, 1, "domain label must not duplicate as a tag pill");

    const ssrCtx = {};
    await renderToString(createSSRApp(TemplatePreview, {
      busy: false,
      item: { ...templateItem, routes: [{ id: "r1", label: "标准路线", steps: ["s1", "s2"] }], slots: [] },
    }), ssrCtx);
    const previewHtml = ssrCtx.teleports?.body || "";
    assert.match(previewHtml, /采购 · v2 · 合同审批/);
    assert.doesNotMatch(previewHtml, /采购 · 采购/);
    assert.doesNotMatch(previewHtml, /procurement/i);

    locale.value = "en";
    assert.equal(domainText("procurement"), "Procurement");
    assert.equal(domainText("sales"), "Sales");
    assert.equal(domainText("logistics"), "Logistics");
    assert.equal(domainText("warehouse"), "Warehouse");
    assert.equal(domainText("product"), "Product");
    assert.equal(domainText("engineering"), "Engineering");
    assert.equal(domainText("compliance"), "Compliance");
    assert.equal(domainText("support"), "Support");
    assert.deepEqual(visibleTemplateTags("procurement", ["Procurement", "Vendor", "vendor"]), ["Vendor"]);
  } finally {
    locale.value = saved;
  }
});

test("2026-12-31v3 & v4 UI: protocol_error honesty, WL-9104 folding, honest confirm scope, archivedOriginals, ReceiptPanel, OpeningCard & connector badges", async () => {
  const { delivered, hasProtocolError } = await vite.ssrLoadModule("/src/utils/orderOutcome.ts");
  const structuredMod = await vite.ssrLoadModule("/src/utils/structuredPreview.ts");
  const { default: Track } = await vite.ssrLoadModule("/src/components/work/LampTrack.vue");
  const { default: LedgerPage } = await vite.ssrLoadModule("/src/components/work/LedgerPage.vue");
  const { default: ReceiptPanel } = await vite.ssrLoadModule("/src/components/work/ReceiptPanel.vue");
  const { default: StructuredValuePreview } = await vite.ssrLoadModule("/src/components/work/StructuredValuePreview.vue");
  const { default: ActionComparison } = await vite.ssrLoadModule("/src/components/work/ActionComparison.vue");
  const { default: OpeningCard } = await vite.ssrLoadModule("/src/components/work/OpeningCard.vue");
  const { default: EnterpriseConnectors } = await vite.ssrLoadModule("/src/components/connectors/EnterpriseConnectors.vue");
  const { locale } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const { createMemoryHistory, createRouter } = await import("vue-router");
  const { readFileSync } = await import("node:fs");
  const path = await import("node:path");
  const root = path.resolve(import.meta.dirname, "..");
  const saved = locale.value;
  try {
    locale.value = "zh";

    // 1.1: protocol_error flag disables green delivered state and renders warning banner + conclusion.
    const errOutcome = { original_count: 1, flags: ["protocol_error"], child_flags: [] };
    assert.equal(delivered(errOutcome), false);
    assert.equal(hasProtocolError(errOutcome), true);

    const errOrder = {
      kind: "crm_followup",
      order_id: "ord-403",
      title: "CRM 跟进写回",
      subject: "20号补测 CRM 403",
      intent: "写CRM",
      revision: 3,
      goal_met: true,
      outcome: errOutcome,
      result_summary: "CRM 返回 HTTP 403（未写入），已留存失败回执原件。",
      external_attempted: true,
      external_attempt_count: 1,
      external_receipt_count: 1,
      external_adopted_count: 1,
      external_error_count: 1,
      external_unadopted_count: 0,
      can_write: true,
      can_approve: true,
      steps: [{
        id: "write_crm", label: "写 CRM 跟进", state: "done", kind: "action", write_count: 1,
        expected_files: ["any_file"], files: [{ filename: "receipt.json", sha256: "a1" }],
        receipts: [{
          receipt_id: "rcpt_403", kind: "action", handler: "crm.write", capability_title: "写 CRM 跟进",
          adopted: true, http_status: 403, raw_body: { error: "forbidden" }, files: [],
        }],
      }],
      closed_steps: [],
      not_reached_steps: [],
    };
    const errTrackHtml = await renderToString(createSSRApp(Track, { order: errOrder }));
    assert.match(errTrackHtml, /已归档 · 含协议错误回执/);
    assert.match(errTrackHtml, /run-conclusion[\s\S]*CRM 返回 HTTP 403（未写入）/);
    assert.match(errTrackHtml, /class="[^"]*\bwarn\b[^"]*\brun-banner\b|class="[^"]*\brun-banner\b[^"]*\bwarn\b/);

    // Ledger card badge shows protocol error warning rather than clean delivered green.
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/:pathMatch(.*)*", component: { render: () => null } }],
    });
    await router.push("/ledger?tab=mine");
    await router.isReady();
    const ledgerHtml = await renderToString((() => {
      const app = createSSRApp({
        ...LedgerPage,
        setup(p, ctx) {
          const s = LedgerPage.setup(p, ctx);
          s.scope.value = "mine";
          s.items.value = [{
            kind: "crm_followup", order_id: "ord-403", version: 1, owner: "alice",
            title: "CRM 跟进写回", intent: "写CRM", subject: "20号补测 CRM 403",
            domain: "sales", status: "goal_met", updated: "2026-12-31T10:00:00Z",
            outcome: errOutcome,
            result_summary: "CRM 返回 HTTP 403（未写入）。",
            external_attempt_count: 1, external_receipt_count: 1, external_adopted_count: 1, external_error_count: 1, external_unadopted_count: 0,
            lamps: [{ id: "write_crm", label: "写 CRM 跟进", kind: "action", state: "done" }],
          }];
          return s;
        },
      });
      app.use(router);
      return app;
    })());
    assert.match(ledgerHtml, /st-warn/);
    assert.match(ledgerHtml, /已归档 · 含协议错误回执/);
    assert.ok(ledgerHtml.indexOf("result-summary") < ledgerHtml.indexOf("outcome-notes"), "result_summary must appear before outcome tags on ledger card");

    // 1.1 WL-9104: Historical unadopted 503 + adopted 200 on a DONE step folds 503 into older-group without error alert.
    const wl9104Step = {
      id: "write_crm", label: "写外部系统", state: "done", kind: "action", write_count: 1,
      expected_files: [], files: [],
      receipts: [
        { receipt_id: "rcpt_503", request_id: "req_9104", kind: "action", handler: "erp.write", capability_title: "写外部系统", adopted: false, http_status: 503, raw_body: { err: "unavailable" }, files: [] },
        { receipt_id: "rcpt_200", request_id: "req_9104", kind: "action", handler: "erp.write", capability_title: "写外部系统", adopted: true, http_status: 200, raw_body: { ok: true }, files: [] },
      ],
    };
    const wlPanelHtml = await renderToString(createSSRApp(ReceiptPanel, { step: wl9104Step, editable: false, embedded: true }));
    assert.match(wlPanelHtml, /class="older-group"/);
    assert.ok(wlPanelHtml.indexOf("rcpt_200") < wlPanelHtml.indexOf("older-group"), "adopted 200 must stay primary");
    assert.ok(wlPanelHtml.indexOf("older-group") < wlPanelHtml.indexOf("rcpt_503"), "historical unadopted 503 must fold into older-group");

    // 1.3: Required step skip card displays required-step notice on LampTrack.
    const reqSkipOrder = {
      kind: "purchase_rush", order_id: "ord-skip-req", title: "采购插单", intent: "插单",
      revision: 4, goal_met: false, can_write: true, can_approve: true,
      steps: [{ id: "rfq_draft", label: "保存询价草稿", state: "todo", kind: "delivery", optional: false, expected_files: ["rfq.md"], files: [], receipts: [] }],
      closed_steps: [], not_reached_steps: [],
    };
    const reqSkipHtml = await renderToString(createSSRApp(Track, {
      order: reqSkipOrder,
      card: { type: "skip", id: "c1", step: "rfq_draft", revision: 4, reason: "缺口为0", required_step: true },
    }));
    assert.match(reqSkipHtml, /此步骤原为模板必经步骤/);

    // 2.2: EnterpriseConnectors renders explicit protocol badge + bound tool/endpoint directly in capability list.
    const connRouter = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/:pathMatch(.*)*", component: { render: () => null } }],
    });
    await connRouter.push("/admin/connectors");
    await connRouter.isReady();
    const connHtml = await renderToString((() => {
      const app = createSSRApp({
        ...EnterpriseConnectors,
        setup(p, ctx) {
          const s = EnterpriseConnectors.setup(p, ctx);
          s.directory.value = {
            connectors: [{
              id: "sys-1", slug: "srm", name: "SRM 采购", description: "", allowed_hosts: ["srm.local"],
              credential_slot: "srm", credential_fields: [], personal_credential_fields: [],
              base_url_test: "https://srm.local", base_url_prod: "",
              credentials: { test: { keys: [], configured: false }, prod: { keys: [], configured: false } },
              capabilities: [
                { name: "srm.query", title: "查回执", description: "", kind: "capture", driver: "http_declarative", default_output_file: "snap.json", param_schema: [], spec: { method: "GET", endpoint: "/api/receipt" }, http_status: 200, verified_at: "2026-12-31T01:00:00Z" },
                { name: "srm.save", title: "存草稿", description: "", kind: "action", driver: "mcp_sealed", default_output_file: "rcpt.json", param_schema: [], spec: { service: "srm_mcp", execute: "save_draft" }, verified_at: "2026-12-31T01:00:00Z" },
              ],
            }],
            ungrouped: [],
          };
          s.system.value = s.directory.value.connectors[0];
          return s;
        },
      });
      app.use(connRouter);
      return app;
    })());
    assert.match(connHtml, /proto-http_declarative[^>]*>HTTP</);
    assert.match(connHtml, /GET \/api\/receipt/);
    assert.match(connHtml, /proto-mcp_sealed[^>]*>MCP</);
    assert.match(connHtml, /srm_mcp\.save_draft/);

    // v4 P1-1: Never guess business record counts from arbitrary arrays (no batchCollectionCount, no "共 N 条" on button).
    assert.equal("batchCollectionCount" in structuredMod, false, "batchCollectionCount must be removed");
    const supplierOrder = {
      kind: "create_vendor", order_id: "ord-vendor-1", title: "新建供应商", intent: "建档",
      revision: 2, goal_met: false, can_write: true, can_approve: true,
      preview: {
        step: "create", token: "tok_v", capability_title: "创建供应商",
        prepared: { after: { name: "甲供应商", tags: ["A类", "华东", "优先"] } },
      },
      steps: [{ id: "create", label: "创建供应商", state: "todo", kind: "action", expected_files: ["receipt.json"], files: [], receipts: [] }],
      closed_steps: [], not_reached_steps: [],
    };
    const supplierHtml = await renderToString(createSSRApp(Track, { order: supplierOrder }));
    assert.match(supplierHtml, />确认执行</);
    assert.doesNotMatch(supplierHtml, /共 3 条/);

    const notifyOrder = {
      kind: "send_orders", order_id: "ord-notify-1", title: "发送订单", intent: "发送",
      revision: 2, goal_met: false, can_write: true, can_approve: true,
      preview: {
        step: "send", token: "tok_n", capability_title: "发送通知",
        prepared: { after: { orders: [{ id: "O1" }, { id: "O2" }], recipients: ["u1", "u2", "u3", "u4", "u5"] } },
      },
      steps: [{ id: "send", label: "发送通知", state: "todo", kind: "action", expected_files: ["receipt.json"], files: [], receipts: [] }],
      closed_steps: [], not_reached_steps: [],
    };
    const notifyHtml = await renderToString(createSSRApp(Track, { order: notifyOrder }));
    assert.match(notifyHtml, />确认执行</);
    assert.doesNotMatch(notifyHtml, /共 5 条/);

    // v4 P1-1: Filter scope notice appears ONLY when submitScope=true (after), NEVER on read-only before snapshot!
    const snapshotRows = Array.from({ length: 80 }, (_, idx) => ({ code: `OLD-${idx + 1}`, val: idx }));
    const beforeFilteredHtml = await renderToString(createSSRApp({
      ...StructuredValuePreview,
      setup(p, ctx) {
        const s = StructuredValuePreview.setup(p, ctx);
        s.query.value = "OLD-1";
        return s;
      },
    }, { value: snapshotRows, submitScope: false }));
    assert.doesNotMatch(beforeFilteredHtml, /提交/);
    assert.doesNotMatch(beforeFilteredHtml, /sp-filter-scope/);

    const batchItems = Array.from({ length: 10 }, (_, idx) => ({ sku: `HJ2Q1609${idx}`, qty: idx + 1 }));
    const afterFilteredHtml = await renderToString(createSSRApp({
      ...StructuredValuePreview,
      setup(p, ctx) {
        const s = StructuredValuePreview.setup(p, ctx);
        s.query.value = "HJ2Q16090";
        return s;
      },
    }, { value: batchItems, submitScope: true }));
    assert.match(afterFilteredHtml, /筛选仅用于预览查看（当前显示 1 \/ 10 项），不影响实际提交内容/);

    // ActionComparison passes submit-scope=false for before snapshot and submit-scope=true for after payload.
    const acSrc = readFileSync(path.join(root, "src/components/work/ActionComparison.vue"), "utf8");
    assert.match(acSrc, /:value="r\.raw" :submit-scope="false"/);
    assert.match(acSrc, /:value="rowRaw\(r\.name\)" :submit-scope="true"/);
    const acHtml = await renderToString(createSSRApp(ActionComparison, {
      preview: {
        current_snapshot: { rows: snapshotRows },
        prepared: { after: { lines: batchItems } },
      },
    }));
    assert.match(acHtml, /共 80 条/);
    assert.match(acHtml, /共 10 条/);

    // MCP Apps source & built HTML contain neither batchCollectionCount nor "确认执行（共 N 条）".
    const mcpCardSrc = readFileSync(path.join(root, "mcp-apps/card.ts"), "utf8");
    assert.doesNotMatch(mcpCardSrc, /batchCollectionCount/);
    assert.doesNotMatch(mcpCardSrc, /确认执行（共/);
    const confirmAsset = readFileSync(path.join(root, "../src/pulla/mcp_server/assets/confirm-action.html"), "utf8");
    assert.doesNotMatch(confirmAsset, /确认执行（共/);
    assert.match(confirmAsset, /筛选仅用于预览查看/);

    // v4 P2-2: Two steps delivering same-named report.json with different sha256 stay distinct (count=2) with step labels!
    const sameNameArchivedOrder = {
      kind: "two_report_pack", order_id: "ord-same-name", title: "双阶段报告", intent: "双报告归档",
      revision: 4, goal_met: true,
      outcome: { original_count: 2, flags: [], child_flags: [] },
      can_write: true, can_approve: true,
      steps: [
        { id: "s1", label: "步骤一", state: "done", kind: "delivery", expected_files: ["report.json"], files: [{ filename: "report.json", sha256: "sha_step1_aaa" }], receipts: [] },
        { id: "s2", label: "步骤二", state: "done", kind: "delivery", expected_files: ["report.json"], files: [{ filename: "report.json", sha256: "sha_step2_bbb" }], receipts: [] },
      ],
      closed_steps: [], not_reached_steps: [],
    };
    const sameNameHtml = await renderToString(createSSRApp(Track, { order: sameNameArchivedOrder }));
    assert.match(sameNameHtml, /留档原件 · 2/);
    assert.match(sameNameHtml, /report\.json · 步骤一/);
    assert.match(sameNameHtml, /report\.json · 步骤二/);

    // 3.2: ReceiptPanel hides selectToAdoptHint when busy=true and shows assistantReviewingHint when assistantRunning=true.
    const rcptTodoStep = {
      id: "post", label: "入账", state: "todo", kind: "action", expected_files: [], files: [],
      receipts: [{ receipt_id: "r1", kind: "action", handler: "erp.post", capability_title: "入账", adopted: false, http_status: 200, raw_body: {}, files: [] }],
    };
    const busyPanelHtml = await renderToString(createSSRApp(ReceiptPanel, { step: rcptTodoStep, editable: true, busy: true }));
    assert.doesNotMatch(busyPanelHtml, /请先勾选上方要采纳的回执/);
    const runningPanelHtml = await renderToString(createSSRApp(ReceiptPanel, { step: rcptTodoStep, editable: true, assistantRunning: true }));
    assert.doesNotMatch(runningPanelHtml, /请先勾选上方要采纳的回执/);
    assert.match(runningPanelHtml, /助手正在核对本步骤回执/);

    // 3.4: OpeningCard with batch=true and modelConfigured=true keeps assistant enabled by default (not forced manual!).
    let batchUseAssistant = false;
    await renderToString(createSSRApp({
      ...OpeningCard,
      setup(p, ctx) {
        const s = OpeningCard.setup(p, ctx);
        batchUseAssistant = s.useAssistant.value;
        return s;
      },
    }, {
      sid: "s1",
      batch: true,
      modelConfigured: true,
      card: { id: "c-batch", type: "opening", kind: "demo", intent: "批量卡1", scope: {}, steps: ["s1"], labels: { s1: "交付" } },
    }));
    assert.equal(batchUseAssistant, true, "batch opening card with configured model must default to assistant execution");

    // 3.3 & 3.4: SessionPane enterprise archive visibility bar & producing badge; FileManager compact mtime/size.
    const sessionPaneSrc = readFileSync(path.join(root, "src/components/SessionPane.vue"), "utf8");
    assert.match(sessionPaneSrc, /archive-visibility-bar/);
    assert.match(sessionPaneSrc, /chat\.startPrivateNewChat/);
    assert.match(sessionPaneSrc, /chat\.progress\.producingTag/);
    assert.match(sessionPaneSrc, /allow_required: true/);
    const fmSrc = readFileSync(path.join(root, "src/components/files/FileManager.vue"), "utf8");
    assert.match(fmSrc, /fm-compact-meta/);
    assert.match(fmSrc, /fm-producing-tag/);
  } finally {
    locale.value = saved;
  }
});

test("a delayed drop stays with its original draft and a new upload waits for its own files", async t => {
  const { default: Pane } = await vite.ssrLoadModule("/src/components/SessionPane.vue");
  const { api } = await vite.ssrLoadModule("/src/api.ts");
  const pane = await setupForm(Pane, { sessionId: "", studio: true });
  const upload = t.mock.method(api, "uploadFile", async (id, file, path) => ({ path }));
  let finish;
  pane.stageFiles(new Promise(resolve => { finish = resolve; }));
  const old = pane.readingFiles;
  pane.draftEpoch++;
  finish([new File(["old"], "old.txt")]);
  assert.equal(await old, false);
  pane.stageFiles(new Promise(resolve => { finish = resolve; }));
  const sent = pane.uploadPending("new");
  assert.equal(upload.mock.callCount(), 0);
  finish([new File(["current"], "current.txt")]);
  assert.deepEqual(await sent, ["uploads/current.txt"]);
  assert.equal(upload.mock.callCount(), 1);
});

test("account references reuse the full virtual path without transferring file contents", async t => {
  const { default: Pane } = await vite.ssrLoadModule("/src/components/SessionPane.vue");
  const pane = await setupForm(Pane, { sessionId: "", studio: true });
  const fetch = t.mock.method(globalThis, "fetch", () => assert.fail("a reference is not an upload"));
  for (const path of ["memo.txt", "/pulla/files/a b.txt", "/pulla/home/a b.txt", "/pulla/home/report$&.csv"]) {
    pane.text.value = "read @";
    pane.pickMention({ path, kind: "file" });
    assert.equal(pane.text.value, `read @${JSON.stringify(path)} `);
    assert.deepEqual(await pane.uploadPending("s"), []);
  }
  assert.equal(fetch.mock.callCount(), 0);
});

test("composer looks up suggestions on demand and drops late replies from a previous draft", async t => {
  const { useComposerSuggestions } = await vite.ssrLoadModule("/src/utils/composerSuggestions.ts");
  const { api } = await vite.ssrLoadModule("/src/api.ts");
  const { fileApi } = await vite.ssrLoadModule("/src/fileApi.ts");
  const text = ref("hello"), draft = ref("one"), scope = effectScope();
  t.after(() => scope.stop());
  const skills = t.mock.method(api, "mySkills", async () => ({ skills: [{ name: "test", enabled: true }] }));
  const pending = [];
  const list = t.mock.method(fileApi, "list", root => new Promise(resolve => pending.push(
    () => resolve({ files: [{ path: root + "/memo.txt", kind: "file" }] })
  )));
  const local = ref([{ path: "memo.txt" }]);
  const menu = scope.run(() => useComposerSuggestions(text, local, () => [], draft));
  assert.equal(skills.mock.callCount(), 0);
  assert.equal(list.mock.callCount(), 0);
  text.value = "/";
  await nextTick();
  assert.equal(skills.mock.callCount(), 1);
  assert.equal(list.mock.callCount(), 0);
  text.value = "@";
  await nextTick();
  assert.equal(list.mock.callCount(), 2);
  const previous = pending.splice(0);
  draft.value = "two";
  await nextTick();
  assert.equal(pending.length, 2);
  previous.forEach(finish => finish());
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(menu.mentionItems.value.map(f => f.path), ["memo.txt"]);
  pending.forEach(finish => finish());
  await new Promise(resolve => setImmediate(resolve));
  const account = ["/pulla/files/memo.txt", "/pulla/home/memo.txt"];
  assert.deepEqual(menu.mentionItems.value.map(f => f.path), ["memo.txt", ...account]);
  local.value = Array.from({ length: 12 }, (_, i) => ({ path: String(i) }));
  assert.deepEqual(menu.mentionItems.value.slice(-2).map(f => f.path), account);
  menu.mentionDismissed.value = true;
  assert.deepEqual(menu.mentionItems.value, []);
});

test("skill conflicts and template errors use stable API codes even after a locale change", async () => {
  const { locale, setLocale, t, requestErrorMessage } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const original = locale.value;
  try {
    setLocale("en");
    for (const [code, key] of [
      ["skill_name_exists", "skill.nameExists"],
      ["invalid_template_json", "studio.list.importJsonInvalid"],
      ["invalid_template_yaml", "studio.list.importYamlInvalid"],
    ]) {
      assert.equal(requestErrorMessage(Object.assign(new Error("server"), { code }), "fallback"), t(key));
    }
    assert.equal(requestErrorMessage(new Error("specific detail"), "fallback"), "specific detail");
  } finally {
    setLocale(original);
  }
});

test("step translation follows state and preserves business text verbatim", async () => {
  const { localizeStepMissing, localizeOrderNext } = await vite.ssrLoadModule("/src/utils/workStepDisplay.ts");
  const { t } = await vite.ssrLoadModule("/src/i18n/index.ts");
  const first = { label: "A」B", state: "todo", waiting_confirm: true, missing: "changed wording" };
  const later = { state: "grey", missing: "other wording" };
  const reason = t("work.track.missingWaitingConfirm");
  assert.equal(localizeOrderNext({ steps: [first], next: first.missing }), reason);
  assert.equal(localizeOrderNext({ frozen: {message: "frozen"}, steps: [first] }), "frozen");
  assert.equal(localizeStepMissing(later, [first, later]), t("work.track.missingFirstStep", { step: first.label, reason }));
  assert.equal(localizeStepMissing({ state: "todo", missing: "客户还没办理" }), "客户还没办理");
});

test("chat clears a removed preset and preserves real model errors", async t => {
  const { default: Pane } = await vite.ssrLoadModule("/src/components/SessionPane.vue");
  const pane = await setupForm(Pane, { sessionId: "", studio: true });
  let choices = [{ id: "mine" }], status = 400;
  t.mock.method(globalThis, "fetch", async url => String(url).endsWith("/choices")
    ? Response.json({ choices }) : Response.json({ error: "model error" }, { status }));
  pane.pendingModel.value = "mine";
  await assert.rejects(pane.applyPendingModel("s"), { status: 400 });
  assert.equal(pane.pendingModel.value, "mine");
  choices = [];
  status = 503;
  await assert.rejects(pane.applyPendingModel("s"), { status: 503 });
  status = 400;
  await pane.applyPendingModel("s");
  assert.equal(pane.pendingModel.value, "");
});

test("template tags deduplicate before applying both published and draft limits", async () => {
  const { templateTags } = await vite.ssrLoadModule("/src/directory.ts");
  assert.deepEqual(templateTags(" A，B、A, "), ["A", "B"]);
  assert.equal(templateTags("a,b,c,d,e,f,g,h,i"), null);
  assert.equal(templateTags("长".repeat(33)), null);
  assert.deepEqual(templateTags("🌿".repeat(32)), ["🌿".repeat(32)]);
});

test("designer keeps human changes through a concurrent agent refresh until explicit reload", async t => {
  const { default: Board } = await vite.ssrLoadModule("/src/components/work/DesignBoard.vue");
  const form = await setupForm(Board, { tid: "t", sid: "s", expanded: false });
  const draft = (n, title) => ({ id: "t", draft: { draft_no: n, body: { title, slots: [], routes: [] } } });
  form.apply(draft(1, "原方案"));
  form.draft.value.title = "人工修改";
  form.dirty.value = true; // SSR ends the component watchers after rendering.
  t.mock.method(globalThis, "fetch", async () => Response.json(draft(2, "助手修订")));
  await form.refresh(true);
  assert.equal(form.conflict.value, true);
  assert.equal(form.draft.value.title, "人工修改");
  await form.refresh(true, true);
  assert.equal(form.conflict.value, false);
  assert.equal(form.draft.value.title, "助手修订");
});

test("chat modes save on click, with separate default and Full Auto consent", async () => {
  const { default: Picker } = await vite.ssrLoadModule("/src/components/ExecutionModePicker.vue");
  const saved = [];
  const form = await setupForm(Picker, {
    state: { allow_full_auto: true, effective_permission_level: "default", default_permission_level: "default" },
    saving: false, error: "", save: async (...args) => { saved.push(args); return true; },
  });
  for (const mode of ["permissive", "strict", "default"]) await form.select(mode);
  assert.deepEqual(saved.map(([mode, useDefault]) => [mode, useDefault]), [
    ["permissive", false], ["strict", false], ["default", false],
  ]);
  await form.apply("permissive", undefined, true);
  assert.deepEqual(saved[3], ["permissive", true, undefined]);
  await form.select("full_auto");
  assert.equal(form.consent.value, true);
  assert.equal(saved.length, 4);
  const consent = { terms_accepted: true, confirm_steps: 2 };
  await form.apply("full_auto", consent);
  assert.deepEqual(saved[4], ["full_auto", false, consent]);
});

test("only a known missing model selects manual handling on the opening card", async () => {
  const { default: OpeningCard } = await vite.ssrLoadModule("/src/components/work/OpeningCard.vue");
  for (const props of [{}, {modelConfigured: true}, {modelConfigured: false}]) {
    const form = await setupForm(OpeningCard, {sid: "", ...props});
    assert.equal(form.hasModel.value, props.modelConfigured !== false);
    assert.equal(form.useAssistant.value, props.modelConfigured !== false);
  }
});

test("follow-ups show their time and count before the user opens the transcript", async () => {
  const { default: Updates } = await vite.ssrLoadModule("/src/components/work/ArchiveUpdates.vue");
  const order = {kind: "lookup", order_id: "abc"};
  const render = () => renderToString(createSSRApp(Updates, {order}));
  assert.doesNotMatch(await render(), /<summary/);
  order.post_archive_updates = {message_count: 3, latest_at: "2027-01-01T01:36:00Z"};
  assert.match(await render(), /<summary[^>]*>[^<]*3[^<]*2027/);
});

test("only exact, local file references get links, including scripts", async () => {
  const {replyFiles} = await vite.ssrLoadModule("/src/utils/replyFiles.ts");
  const paths = ["file.csv", "i.py", ".a", "imports/old.csv", "uploads/a.csv", "a.csv", "a.csv.bak", "new/file.csv", "new/report 2.xlsx", "二期.csv", "2.xlsx"];
  const files = paths.map(path => ({path, kind: "file", modified: 12345678, size: 20}));
  const linked = text => replyFiles(text, [...files, {kind:"dir",path:"new"}], "s").map(f => f.path);
  assert.deepEqual(linked("new/file.csv，new/report 2.xlsx"), ["new/file.csv","new/report 2.xlsx"]);
  assert.deepEqual(linked("missing/file.csv imports/old.csv uploads/a.csv .a new /pulla/sessions/other/a.csv"), []);
  assert.deepEqual(linked("myfile.csv a.csv.bak 交付 `i.py` 二期.csv。"), ["i.py","a.csv.bak","二期.csv"]);
  assert.deepEqual(linked("new/report 2.xlsx 和 2.xlsx"), ["new/report 2.xlsx", "2.xlsx"]);
  assert.deepEqual(linked("见 /pulla/sessions/s/file.csv 或 ./file.csv"), ["file.csv"]);
});
