import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/utils/interactiveSend.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
}).outputText;
const {
  findActiveInteractiveCard,
  resolveComposerSendMode,
  dispatchInteractiveFreeText,
} = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);

test("resolveComposerSendMode routes active A2UI form or question card to interactive_free_text instead of supplement", () => {
  const formCard = {
    request_id: "req-form-1",
    tool: "RequestUserInteraction",
    kind: "form",
    fields: [{ name: "supplier", label: "供应商", type: "text" }],
  };
  const questionCard = {
    request_id: "req-q-1",
    tool: "AskUserQuestion",
    kind: "question",
    questions: [{ question: "选择环境", options: [{ label: "测试" }] }],
  };
  const bashCard = {
    request_id: "req-bash-1",
    tool: "Bash",
    kind: "permission",
  };

  assert.equal(findActiveInteractiveCard([bashCard, formCard])?.request_id, "req-form-1");
  assert.equal(findActiveInteractiveCard([bashCard, questionCard])?.request_id, "req-q-1");
  assert.equal(findActiveInteractiveCard([bashCard]), null);

  assert.equal(
    resolveComposerSendMode({ busy: true, activeInteractiveCard: formCard }),
    "interactive_free_text",
  );
  assert.equal(
    resolveComposerSendMode({ busy: true, activeInteractiveCard: questionCard }),
    "interactive_free_text",
  );
  assert.equal(
    resolveComposerSendMode({ busy: true, activeInteractiveCard: null }),
    "supplement",
  );
  assert.equal(
    resolveComposerSendMode({ busy: false, activeInteractiveCard: null }),
    "new_turn",
  );
});

test("dispatchInteractiveFreeText resolves permission with free_text, removes card, and appends to live turn messages (never above form)", async () => {
  const calls = [];
  const remainingCards = [
    {
      request_id: "req-form-42",
      tool: "RequestUserInteraction",
      kind: "form",
      fields: [{ name: "info", label: "资料", type: "textarea" }],
    },
  ];
  const historicalMessages = [{ seq: 1, role: "user", text: "我要给悦婴建档" }];
  const liveTurnUserMessages = [];

  await dispatchInteractiveFreeText({
    sessionId: "sess-1",
    card: remainingCards[0],
    message: "供应商全称：昆山童悦婴童用品有限公司，联系人张三",
    resolvePermission: async (sid, rid, decision, answers, opts) => {
      calls.push({ sid, rid, decision, answers, opts });
      return { ok: true };
    },
    removeCard: (rid) => {
      const idx = remainingCards.findIndex((c) => c.request_id === rid);
      if (idx >= 0) remainingCards.splice(idx, 1);
    },
    appendLiveUserMessage: (entry) => {
      liveTurnUserMessages.push(entry);
    },
  });

  assert.deepEqual(calls, [
    {
      sid: "sess-1",
      rid: "req-form-42",
      decision: "allow",
      answers: undefined,
      opts: { free_text: "供应商全称：昆山童悦婴童用品有限公司，联系人张三" },
    },
  ]);
  assert.equal(remainingCards.length, 0);
  // Historical transcript above liveTools/form is untouched; message goes into chronological liveTurnUserMessages
  assert.equal(historicalMessages.length, 1);
  assert.deepEqual(liveTurnUserMessages, [
    { id: "req-form-42", text: "供应商全称：昆山童悦婴童用品有限公司，联系人张三" },
  ]);
});

test("denying a permission with new instructions sends just one refusal", async () => {
  const calls = [], messages = [], removed = [];
  await dispatchInteractiveFreeText({
    sessionId: "s", card: { request_id: "req", tool: "Bash" },
    message: "只看现有文件", deny: true,
    resolvePermission: async (...args) => calls.push(args),
    removeCard: id => removed.push(id),
    appendLiveUserMessage: entry => messages.push(entry),
  });
  assert.deepEqual(calls, [["s", "req", "deny", undefined, { free_text: "只看现有文件" }]]);
  assert.deepEqual(removed, ["req"]);
  assert.deepEqual(messages, [{ id: "req", text: "只看现有文件" }]);
});
