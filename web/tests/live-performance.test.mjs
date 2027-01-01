import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

function loadTs(relPath, replacements = []) {
  let source = readFileSync(new URL(relPath, import.meta.url), "utf8");
  for (const [from, to] of replacements) source = source.replace(from, to);
  const compiled = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
  }).outputText;
  return import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);
}

const streamMod = await loadTs("../src/stream.ts");
const streamDataUri = `data:text/javascript;base64,${Buffer.from(
  ts.transpileModule(readFileSync(new URL("../src/stream.ts", import.meta.url), "utf8"), {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
  }).outputText,
).toString("base64")}`;

const {
  LIVE_TOOLS_COLLAPSE_THRESHOLD,
  LIVE_TOOLS_TAIL_SIZE,
  windowLiveTools,
  StreamTextBuffer,
  createThrottledRefresh,
} = await loadTs("../src/utils/livePerformance.ts", [
  ['from "../stream"', `from "${streamDataUri}"`],
]);

test("F2 windowLiveTools collapses 200 live tool steps to the latest window and counts earlier failures", () => {
  const items = Array.from({ length: 200 }, (_, i) => ({
    stepNumber: i + 1,
    name: "Bash",
    title: "运行命令",
    argsSummary: `step-${i + 1}`,
    ok: i === 5 || i === 120 || i === 198 ? false : true,
    running: i === 199,
  }));

  const collapsed = windowLiveTools(items, false);
  assert.equal(collapsed.visible.length, LIVE_TOOLS_TAIL_SIZE);
  assert.equal(collapsed.hiddenCount, 200 - LIVE_TOOLS_TAIL_SIZE);
  assert.equal(collapsed.hiddenFailedCount, 2); // indices 5 and 120 are hidden; 198 is visible
  assert.equal(collapsed.visible[0].stepNumber, 191);
  assert.equal(collapsed.visible.at(-1).stepNumber, 200);

  const expanded = windowLiveTools(items, true);
  assert.equal(expanded.visible.length, 200);
  assert.equal(expanded.hiddenCount, 0);
  assert.equal(expanded.hiddenFailedCount, 0);

  const small = windowLiveTools(items.slice(0, LIVE_TOOLS_COLLAPSE_THRESHOLD), false);
  assert.equal(small.visible.length, LIVE_TOOLS_COLLAPSE_THRESHOLD);
  assert.equal(small.hiddenCount, 0);
});

test("F3 StreamTextBuffer throttles 300 rapid deltas and flushes 100% intact text on terminal state", async () => {
  const flushes = [];
  const buf = new StreamTextBuffer((text) => flushes.push(text), 40);
  const chunks = Array.from(
    { length: 300 },
    (_, i) => `第 ${i + 1} 项核对：单号 ORD-${1000 + i}，状态=${i % 2 === 0 ? "已匹配" : "待补件"}，备注段 #${i * 7 + 3}。\n`,
  );
  for (const chunk of chunks) buf.appendDelta(chunk);
  // Before the throttle interval fires, no flush has happened yet.
  assert.equal(flushes.length, 0);
  await new Promise((r) => setTimeout(r, 55));
  assert.equal(flushes.length, 1);
  buf.appendDelta("FINAL-TAIL");
  const finalText = buf.flush();
  assert.equal(finalText, chunks.join("") + "FINAL-TAIL");
  assert.equal(flushes.at(-1), finalText);
  assert.equal(flushes.length, 2);
  assert.ok(typeof streamMod.mergeTextDelta === "function");
});

test("F4 createThrottledRefresh coalesces 50 rapid bursts into bounded calls with trailing sync", async () => {
  let runs = 0;
  let version = 0;
  let observedVersion = 0;
  const refresher = createThrottledRefresh(async () => {
    runs++;
    await new Promise((r) => setTimeout(r, 15));
    observedVersion = version;
  }, 60);

  for (let i = 1; i <= 50; i++) {
    version = i;
    void refresher.trigger({ minIntervalMs: 60 });
  }
  await new Promise((r) => setTimeout(r, 160));
  refresher.cancel();
  assert.ok(runs <= 3, `expected <= 3 refreshes for 50 rapid bursts, got ${runs}`);
  assert.equal(observedVersion, 50);
});

test("F1 and F5 wiring: SessionPane delegates elapsed ticking to TurnElapsed and Workbench polls browser on demand", () => {
  const pane = readFileSync(new URL("../src/components/SessionPane.vue", import.meta.url), "utf8");
  assert.match(pane, /<TurnElapsed\s+:started-at="turnStartedAt"/);
  assert.doesNotMatch(pane, /elapsedTimer|elapsedNow/);

  const wb = readFileSync(new URL("../src/components/Workbench.vue", import.meta.url), "utf8");
  assert.match(wb, /document\.hidden/);
  assert.match(wb, /active\.value === "browser" \|\| !browserSeen\.value/);
  assert.match(wb, /<BrowserPane[^>]+@control="handoff = \$event"/);
});
