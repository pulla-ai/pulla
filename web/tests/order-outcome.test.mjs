import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/utils/orderOutcome.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
}).outputText;
const { delivered, outcomeNotes } = await import(
  `data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`
);

test("only an unqualified archive with originals has a delivered badge", () => {
  const clean = { original_count: 1, flags: [], child_flags: [] };
  assert.ok(delivered(clean));
  assert.equal(delivered(undefined), false);
  assert.equal(delivered({ ...clean, original_count: 0 }), false);
  for (const flag of ["unresolved", "early_close", "no_original", "fallback", "skipped"]) {
    assert.equal(delivered({ ...clean, flags: [flag] }), false);
    assert.equal(delivered({ ...clean, child_flags: [flag] }), false);
  }
});

test("workbench and MCP can distinguish this order from its archived children", () => {
  const result = { original_count: 1, flags: ["skipped"], child_flags: ["early_close", "no_original"] };
  const notes = outcomeNotes(result, key => key, note => "child " + note);
  assert.deepEqual(notes, ["skipped", "child early_close · no_original"]);
  assert.deepEqual(outcomeNotes(undefined), []);
});
