import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const read = path => readFileSync(new URL("../src/" + path, import.meta.url), "utf8");
const js = ts.transpileModule(read("utils/workStatus.ts"), {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
}).outputText;
const { externalStateBadge: badge, keepStepOpen } = await import(
  "data:text/javascript;base64," + Buffer.from(js).toString("base64")
);
const t = (key, args = {}) => key + " " + Object.values(args).join(" ");

test("confirmed, pending and preview writes have distinct, cumulative labels", () => {
  const work = { external_write_count: 2, last_external_write: "ERP", last_external_write_at: "2026-01-01" };
  assert.match(badge(t, null, { external_write_count: 0 }).text, /extNone/);
  assert.match(badge(t, null, { external_attempted: true, external_write_count: 0 }).text, /extSent/);
  const waiting = { external_unadopted_count: 1, external_write_count: 0 };
  assert.match(badge(t, null, waiting).text, /extReceived 1/);
  assert.doesNotMatch(badge(t, null, waiting).text, /extNone/);
  assert.match(badge(t, null, { ...work, external_unadopted_count: 1 }).text, /extAdopted 2.*extReceived 1/);
  assert.equal(badge(t, null, {}), null);
  assert.match(badge(t, null, work).text, /extAdopted 2.*ERP/);
  assert.match(badge(t, null, work, { started_at: "2026-01-02" }).text, /noNewWrite/);
  assert.match(badge(t, { state: "preview_not_sent" }, work).text, /extPreview.*extAdopted 2/);
  assert.match(badge(t, { state: "sent_pending_reconcile", request_id: "123456789" }, work).text, /12345678 .*extAdopted 2/);
  assert.match(badge(t, null, null, { test_write_count: 1, turn_test_attempts: 0 }).text, /noNewTest.*testWrites 1/);
});

test("confirming a single action within a mixed step continues the session", () => {
  assert.equal(keepStepOpen({ capabilities: [{}, {}] }, { keep_open: false }), true);
  assert.equal(keepStepOpen({ capabilities: [{}] }), false);
  assert.equal(keepStepOpen({}, { keep_open: true }), true);
  const source = read("components/work/LampTrack.vue");
  assert.match(source, /keep_open: keepStepOpen\(s, displayOrder.preview\)/);
  assert.match(source, /body.keep_open \? t\("work.track.relaySubmitKeepOpen"/);
});

test("selecting a mode on the home page does not create an empty session", () => {
  const pane = read("components/SessionPane.vue");
  const select = pane.slice(pane.indexOf("async function changeMode"), pane.indexOf("const card = detail.value?.work_card"));
  assert.match(select, /if \(!original && !draftModeSession\)[\s\S]*draftPermission =/);
  assert.doesNotMatch(select, /api.createSession/);
  assert.match(pane, /draftModeSession \|\| draftPermission \|\| pendingFiles/);
});
