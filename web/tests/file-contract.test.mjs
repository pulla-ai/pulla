import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/utils/fileContract.ts", import.meta.url), "utf8");
const code = ts.transpileModule(source, {compilerOptions: {
  target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022,
}}).outputText;
const { missingFiles } = await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));

test("manual delivery reports just outstanding files and accepts the same patterns as the server", () => {
  const required = ["reconciliation_diff.xlsx", "diff_items.md", "summary", "*.csv", ".json"];
  const files = [{name: "diff_items.MD"}, {name: "summary.docx"}, {name: "rows.csv"}, {name: "a.json"}];
  assert.deepEqual(missingFiles(required, files), ["reconciliation_diff.xlsx"]);
  files.push({name: "RECONCILIATION_DIFF.xlsx"});
  assert.deepEqual(missingFiles(required, files), []);
  files.shift();
  assert.deepEqual(missingFiles(required, files), ["diff_items.md"]);
  assert.deepEqual(missingFiles(["report"], [{name:"report.1.xlsx"}]), ["report"]);
});
