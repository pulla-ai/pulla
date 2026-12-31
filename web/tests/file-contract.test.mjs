import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/utils/fileContract.ts", import.meta.url), "utf8");
const code = ts.transpileModule(source, {compilerOptions: {
  target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022,
}}).outputText;
const { missingFiles, validFiles, describeFiles } = await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));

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

test("one alternative per required row", () => {
  const patterns = ["report.pdf", "*.xlsx | *.csv"];
  for (const name of ["a.xlsx", "b.CSV"]) {
    assert.deepEqual(missingFiles(patterns, [{ name }]), ["report.pdf"]);
    assert.deepEqual(missingFiles(patterns, [{ name }, { name: "report.pdf" }]), []);
  }
  assert.equal(validFiles(patterns), true);
  for (const bad of ["*.xlsx|", "|report", "x||y", "*.csv|*", "any_file|*.csv", "*", "*.*", ".*"]) {
    assert.equal(validFiles([bad]), false);
  }
  assert.equal(describeFiles(patterns, " or ", ", "), "report.pdf, *.xlsx or *.csv");
});

test("any_file accepts any real original file, rejects empty or generated_summary only, and localizes label", () => {
  assert.equal(validFiles(["any_file"]), true);
  assert.equal(validFiles(["any_file|*.csv"]), false);
  assert.deepEqual(missingFiles(["any_file"], []), ["any_file"]);
  assert.deepEqual(missingFiles(["any_file"], [{ name: "summary.md", generated_summary: true }]), ["any_file"]);
  assert.deepEqual(missingFiles(["any_file"], [{ name: "PR261101-业务资料包.txt" }]), []);
  assert.equal(describeFiles(["any_file"], " 或 ", "、", "任意 1 份真实原件"), "任意 1 份真实原件");
});

test("a storage collision suffix cannot satisfy a second exact filename", () => {
  const files = [{ name: "res.json" }, { name: "res-2.json", original_filename: "res.json" }];
  assert.deepEqual(missingFiles(["res.json", "res-2.json"], files), ["res-2.json"]);
});

test("2026-12-31v3 strict 1-to-1 file matching prevents one file satisfying multiple overlapping slots", () => {
  const expected = ["*.xlsx|*.xls", "*.csv", "门店更正.csv"];
  // 2 files: 门店更正.csv matches the exact slot, leaving *.csv missing!
  assert.deepEqual(
    missingFiles(expected, [{ name: "汇总.xlsx" }, { name: "门店更正.csv" }]),
    ["*.csv"],
  );
  // Adding a 3rd independent CSV satisfies all 3 slots.
  assert.deepEqual(
    missingFiles(expected, [{ name: "汇总.xlsx" }, { name: "门店更正.csv" }, { name: "底单.csv" }]),
    [],
  );
  // Duplicate any_file slots require distinct independent originals.
  assert.deepEqual(missingFiles(["any_file", "any_file"], [{ name: "a.txt" }]), ["any_file"]);
  assert.deepEqual(missingFiles(["any_file", "any_file"], [{ name: "a.txt" }, { name: "b.txt" }]), []);
});
