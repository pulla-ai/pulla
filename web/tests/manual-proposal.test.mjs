import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/utils/manualProposal.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
}).outputText;
const {
  hasStructuredProposalSchema,
  initManualProposalDraft,
  buildManualProposalPayload,
  retainManualProposalDrafts,
} = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);

test("structured proposal_schema builds typed payload and never injects hardcoded comment", () => {
  const step = {
    id: "apply_adjustment",
    action_params: {
      bound_preview: [{ name: "statement_no", label: "对账单号", value: "DZ-3856" }],
      proposal_schema: [
        { name: "amount", label: "金额", type: "number", unit: "元", required: true },
        { name: "reason", label: "原因", type: "string", required: false, default: "价差核销" },
      ],
    },
  };
  assert.equal(hasStructuredProposalSchema(step), true);
  const draft = initManualProposalDraft(step);
  assert.deepEqual(draft, { reason: "价差核销" });

  draft.amount = 128.5;
  const payload = buildManualProposalPayload(step, draft, "ignored freeform text");
  assert.deepEqual(payload, { proposal: { amount: 128.5, reason: "价差核销" } });
  assert.equal("comment" in payload.proposal, false);
});

test("empty proposal_schema (all auto-bound) submits empty proposal object without comment", () => {
  const step = {
    id: "auto_bound_step",
    action_params: {
      bound_preview: [{ name: "statement_no", label: "对账单号", value: "DZ-3856" }],
      proposal_schema: [],
    },
  };
  assert.equal(hasStructuredProposalSchema(step), true);
  assert.deepEqual(buildManualProposalPayload(step, {}, "不应该塞成 comment"), { proposal: {} });
});

test("legacy action without proposal_schema only accepts an explicit JSON object", () => {
  const legacyStep = { id: "writeback" };
  assert.equal(hasStructuredProposalSchema(legacyStep), false);
  assert.deepEqual(buildManualProposalPayload(legacyStep, {}, '{"status":"closed"}'), {
    proposal: { status: "closed" },
  });
  for (const input of ["已核对无误", "[]", "false", "null", '"hello"']) {
    assert.throws(() => buildManualProposalPayload(legacyStep, {}, input));
  }
  assert.deepEqual(buildManualProposalPayload(legacyStep, {}, ""), { proposal: {} });
});

test("retainManualProposalDrafts keeps user input on same-order validation error and clears after step completes", () => {
  const drafts = {
    apply: { amount: 99, reason: "暂未通过校验的输入" },
    other: { note: "已完成步骤" },
  };
  const afterFailure = retainManualProposalDrafts(
    drafts,
    [
      { id: "apply", state: "todo" },
      { id: "other", state: "done" },
    ],
    true,
  );
  assert.deepEqual(afterFailure, { apply: { amount: 99, reason: "暂未通过校验的输入" } });

  const afterOrderSwitch = retainManualProposalDrafts(drafts, [{ id: "apply", state: "todo" }], false);
  assert.deepEqual(afterOrderSwitch, {});
});
