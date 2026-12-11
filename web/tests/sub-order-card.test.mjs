import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { parse, compileScript } from "@vue/compiler-sfc";
import ts from "typescript";

// Run the component's actual setup and action handler without a browser DOM.
const source = readFileSync(new URL("../src/components/work/SubOrderCard.vue", import.meta.url), "utf8");
const { descriptor } = parse(source);
const script = compileScript(descriptor, { id: "sub-order-card-test" });
const compiled = ts.transpileModule(script.content, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
}).outputText;
const require = createRequire(import.meta.url);
const exports = {};
new Function("require", "exports", compiled)(
  name => name === "vue" ? require(name) : {}, exports,
);

for (const scenario of ["auto-completed", "child", "null-focus", "direct-order"]) {
  test(`SubOrderCard emits the authoritative focus: ${scenario}`, async () => {
    const parent = { order_id: "parent", kind: "parent", frozen: false };
    const child = { order_id: "child", kind: "child" };
    const result = scenario === "auto-completed" ? { child, focus: parent }
      : scenario === "null-focus" ? { child, focus: null }
      : scenario === "direct-order" ? parent : { child };
    const emitted = [];
    const setup = exports.default.setup({ order: parent, step: { id: "part", state: "todo" } }, {
      emit: (...args) => emitted.push(args), expose() {},
    });
    await setup.run(async () => result);
    assert.deepEqual(emitted, [["changed", ["auto-completed", "direct-order"].includes(scenario) ? parent : child]]);
    assert.equal(setup.busy.value, false);
    assert.equal(setup.error.value, "");
  });
}
