import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/utils/browserInput.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
}).outputText;
const { browserInputQueue, wheelDelta } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);

test("slow input preserves typing, pressing and click order, coalesces only adjacent events on one tab", async () => {
  const calls = [];
  let finish;
  const q = browserInputQueue(async input => {
    calls.push(input);
    if (calls.length === 1) await new Promise(resolve => { finish = resolve; });
  }, assert.fail);
  q.send({ kind: "click" });
  for (let i = 1; i <= 50; i++) q.send({ kind: "scroll", dx: -1, dy: 3, x: i, y: i });
  q.send({ kind: "scroll", dy: -3, tab: "other" });
  for (const text of ["a", "b", "c"]) q.send({ kind: "type", text });
  q.send({ kind: "press", key: "Enter" });
  q.send({ kind: "move", x: 1 });
  q.send({ kind: "move", x: 9 });
  q.send({ kind: "click" });
  assert.equal(calls.length, 1);
  finish();
  await q.flush();
  assert.deepEqual(calls, [
    { kind: "click" }, { kind: "scroll", dx: -50, dy: 150, x: 50, y: 50 },
    { kind: "scroll", dy: -3, tab: "other" }, { kind: "type", text: "abc" },
    { kind: "press", key: "Enter" }, { kind: "move", x: 9 }, { kind: "click" },
  ]);
});

test("control loss drops queued keys and unknown outcomes never resend inputs", async () => {
  for (const fail of [true, false]) {
    const calls = [], errors = [];
    const q = browserInputQueue(async input => {
      calls.push(input.kind);
      if (fail) throw Error("disconnected");
    }, err => errors.push(err.message));
    q.send({ kind: "click" });
    q.send({ kind: "type", text: "private" });
    if (!fail) q.clear();
    await q.flush();
    assert.deepEqual(calls, ["click"]);
    assert.deepEqual(errors, fail ? ["disconnected"] : []);
  }
});

test("trackpad, line and page wheel deltas map to CSS pixels", () => {
  for (const [deltaMode, factor] of [[0, 1], [1, 16], [2, 768]]) {
    assert.deepEqual(wheelDelta({ deltaMode, deltaX: -0.5, deltaY: 2 }, 768), { dx: -0.5 * factor, dy: 2 * factor });
  }
});
