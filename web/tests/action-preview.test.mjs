import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/utils/actionPreview.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
}).outputText;
const { buildActionPreviewRows } = await import(
  `data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`
);

const zhLabels = {
  summary: "摘要",
  sourceProposal: "本次提案填入",
  sourceProposalOverrodeScope: (orig) => `助手按资料修正（原开单预填：${orig}）`,
  sourceSlotFile: (filename) => `绑定自文件 ${filename}`,
  sourceSlotFileGeneric: "绑定自前置文件",
  sourceSlotData: (step) => `绑定自「${step}」`,
  sourceScope: "来自开单字段",
  sourceConst: "模板固定值",
  sourceDefault: "参数默认值",
  sourceUnknown: "来源未记录",
};

test("buildActionPreviewRows includes unit and passive source labels for all binding origins", () => {
  const prepared = {
    parameters: [
      { name: "customer", label: "客户编码", type: "string" },
      { name: "sheet", label: "底稿附件", type: "file" },
      { name: "snapshot_total", label: "原单总额", type: "integer", unit: "分" },
      { name: "currency", label: "币种", type: "string" },
      { name: "amount_cents", label: "返利金额", type: "integer", unit: "分" },
    ],
    after: {
      customer: "C-100",
      sheet: { filename: "rebate.csv", content: "sku,cents\nS1,900\n" },
      snapshot_total: 900,
      currency: "CNY",
      amount_cents: 450,
    },
  };
  const sources = {
    customer: { origin: "scope", key: "customer_id" },
    sheet: { origin: "slot_files", step: "draft", step_label: "返利底稿", filename: "rebate.csv" },
    snapshot_total: { origin: "slot_data", step: "draft", step_label: "返利底稿", field: "total" },
    currency: { origin: "const" },
    amount_cents: { origin: "proposal" },
  };

  const rows = buildActionPreviewRows(prepared, sources, zhLabels);
  assert.deepEqual(rows, [
    {
      name: "customer",
      label: "客户编码",
      value: "C-100",
      sourceOrigin: "scope",
      sourceLabel: "来自开单字段",
    },
    {
      name: "sheet",
      label: "底稿附件",
      value: "rebate.csv",
      content: "sku,cents\nS1,900\n",
      sourceOrigin: "slot_files",
      sourceLabel: "绑定自文件 rebate.csv",
    },
    {
      name: "snapshot_total",
      label: "原单总额",
      value: "900",
      unit: "分",
      sourceOrigin: "slot_data",
      sourceLabel: "绑定自「返利底稿」",
    },
    {
      name: "currency",
      label: "币种",
      value: "CNY",
      sourceOrigin: "const",
      sourceLabel: "模板固定值",
    },
    {
      name: "amount_cents",
      label: "返利金额",
      value: "450",
      unit: "分",
      sourceOrigin: "proposal",
      sourceLabel: "本次提案填入",
    },
  ]);
});

test("buildActionPreviewRows stays backward compatible when sources are omitted", () => {
  const prepared = {
    parameters: [{ name: "amount_cents", label: "金额", type: "integer", unit: "分" }],
    after: { amount_cents: 120 },
  };
  const rows = buildActionPreviewRows(prepared, undefined, zhLabels);
  assert.deepEqual(rows, [
    { name: "amount_cents", label: "金额", value: "120", unit: "分" },
  ]);

  const legacyAfterOnly = buildActionPreviewRows({ after: { note: "ok" } }, undefined, zhLabels);
  assert.deepEqual(legacyAfterOnly, [{ name: "note", label: "note", value: "ok" }]);
});

test("buildActionPreviewRows formats default and unknown parameter sources", () => {
  const prepared = {
    parameters: [
      { name: "currency", label: "币种", type: "string" },
      { name: "extra", label: "附加字段", type: "string" },
    ],
    after: { currency: "CNY", extra: "val" },
  };
  const sources = {
    currency: { origin: "default" },
    extra: { origin: "unknown" },
  };
  const rows = buildActionPreviewRows(prepared, sources, zhLabels);
  assert.deepEqual(rows, [
    { name: "currency", label: "币种", value: "CNY", sourceOrigin: "default", sourceLabel: "参数默认值" },
    { name: "extra", label: "附加字段", value: "val", sourceOrigin: "unknown", sourceLabel: "来源未记录" },
  ]);
});

test("buildActionPreviewRows renders overrode_scope label when proposal overrides scope prefill", () => {
  const prepared = {
    parameters: [
      { name: "name", label: "供应商名称", type: "string" },
      { name: "note", label: "备注", type: "string" },
    ],
    after: { name: "昆山童悦婴童用品有限公司", note: "常规入驻" },
  };
  const sources = {
    name: { origin: "proposal", overrode_scope: "悦婴", scope_key: "supplier_name" },
    note: { origin: "proposal" },
  };
  const rows = buildActionPreviewRows(prepared, sources, zhLabels);
  assert.deepEqual(rows, [
    {
      name: "name",
      label: "供应商名称",
      value: "昆山童悦婴童用品有限公司",
      sourceOrigin: "proposal",
      sourceLabel: "助手按资料修正（原开单预填：悦婴）",
    },
    {
      name: "note",
      label: "备注",
      value: "常规入驻",
      sourceOrigin: "proposal",
      sourceLabel: "本次提案填入",
    },
  ]);
});


test("untyped previews include every submitted field, independent of order or truthiness", () => {
  const values = { status: "done", amount: 3333, count: 0, confirmed: false, note: null };
  const rows = buildActionPreviewRows({
    change: { fields: { amount: 3333 } }, after: values,
  }, undefined, zhLabels);
  assert.deepEqual(Object.fromEntries(rows.map(row => [row.name, row.value])), {
    fields: '{"amount":3333}', status: 'done', amount: '3333', count: '0', confirmed: 'false', note: 'null',
  });
});

test("a partial parameter list cannot hide actual submitted values", () => {
  const rows = buildActionPreviewRows({
    parameters: [{ name: "a", label: "已声明" }, { name: "absent" }],
    after: { count: 0, a: "text", value: false, last: null },
  }, undefined, zhLabels);
  assert.deepEqual(rows.map(row => [row.label, row.value]), [
    ["已声明", "text"], ["count", "0"], ["value", "false"], ["last", "null"],
  ]);
});
