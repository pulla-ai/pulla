import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/api.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } }).outputText;

function storage() {
  const entries = new Map();
  return {
    get length() { return entries.size; },
    key: index => [...entries.keys()][index] ?? null,
    getItem: key => entries.get(key) ?? null,
    setItem: (key, value) => entries.set(key, value),
    removeItem: key => entries.delete(key),
  };
}

async function client() {
  return import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}#${Math.random()}`);
}

test("account switches reset the shell and pending chat navigation in this tab and across tabs", async t => {
  const previous = { window: globalThis.window, localStorage: globalThis.localStorage, sessionStorage: globalThis.sessionStorage };
  t.after(() => { Object.assign(globalThis, previous); });
  globalThis.window = new EventTarget();
  globalThis.localStorage = storage();
  globalThis.sessionStorage = storage();
  const api = await client();
  const changes = [];
  const stop = api.observeSession((actor, last, external) => changes.push([actor, last, external]));
  api.setSession("a", "alice");
  sessionStorage.setItem("pulla.searchHit", "alice-only");
  sessionStorage.setItem("pulla.handoff.abc", "alice-only");
  api.setSession("a2", "alice");
  assert.equal(sessionStorage.getItem("pulla.searchHit"), "alice-only");
  localStorage.setItem("pulla.actor", "bob");
  localStorage.setItem("pulla.token", "b");
  window.dispatchEvent(Object.assign(new Event("storage"), { key: "pulla.token" }));
  assert.equal(sessionStorage.getItem("pulla.searchHit"), null);
  assert.equal(sessionStorage.getItem("pulla.handoff.abc"), null);
  api.clearSession();
  stop();
  api.setSession("c", "carol");
  assert.deepEqual(changes, [["alice", "", false], ["bob", "alice", true], ["", "bob", false]]);
});

test("the current account still receives the original unauthorized status", async t => {
  const previous = { fetch: globalThis.fetch, localStorage: globalThis.localStorage };
  t.after(() => { Object.assign(globalThis, previous); });
  globalThis.localStorage = storage();
  const api = await client();
  api.setSession("a", "alice");
  globalThis.fetch = async () => new Response('{"error":"expired"}', { status: 401 });
  await assert.rejects(api.request("/api/me"), { message: "expired", status: 401 });
  assert.equal(api.getToken(), "");
});

test("retry cannot adopt the newly signed-in account", async t => {
  const savedFetch = globalThis.fetch;
  const savedStorage = globalThis.localStorage;
  t.after(() => { globalThis.fetch = savedFetch; globalThis.localStorage = savedStorage; });
  globalThis.localStorage = storage();
  const api = await client();
  api.setSession("alice-token", "alice");
  let calls = 0;
  globalThis.fetch = async () => { calls++; return new Response(null, { status: 503 }); };
  const result = api.request("/api/sessions");
  await new Promise(resolve => setTimeout(resolve, 10));
  api.setSession("bob-token", "bob");
  await assert.rejects(result, /账号已切换/);
  assert.equal(calls, 1);
  assert.equal(api.getToken(), "bob-token");
});

test("a delayed unauthorized response cannot log out a different account", async t => {
  const savedFetch = globalThis.fetch;
  const savedStorage = globalThis.localStorage;
  t.after(() => { globalThis.fetch = savedFetch; globalThis.localStorage = savedStorage; });
  globalThis.localStorage = storage();
  const api = await client();
  api.setSession("alice-token", "alice");
  let release;
  let reading;
  const started = new Promise(resolve => { reading = resolve; });
  let unauthorized = false;
  api.setUnauthorizedHandler(() => { unauthorized = true; });
  globalThis.fetch = async () => ({
    status: 401, ok: false, headers: new Headers(),
    json: () => { reading(); return new Promise(resolve => { release = resolve; }); },
  });
  const result = api.request("/api/sessions");
  await started;
  api.setSession("bob-token", "bob");
  release({ error: "expired" });
  await assert.rejects(result, /账号已切换/);
  assert.equal(api.getToken(), "bob-token");
  assert.equal(unauthorized, false);
});


test("continue and related opening send the visible order selection explicitly", async t => {
  const savedFetch = globalThis.fetch;
  const savedStorage = globalThis.localStorage;
  t.after(() => { globalThis.fetch = savedFetch; globalThis.localStorage = savedStorage; });
  globalThis.localStorage = storage();
  const { api } = await client();
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, ...JSON.parse(options.body) });
    return new Response("{}", { status: 200 });
  };
  const order = { kind: "triage", order_id: "order-a", revision: 4, subject: "only for display" };
  await api.continueWork("sid", order, "report", "continue");
  const { request_id, ...target } = calls[0].continue_work;
  assert.match(request_id, /^[0-9a-f]{32}$/);
  assert.deepEqual(target, { kind: "triage", order_id: "order-a", revision: 4, step: "report" });
  assert.equal(calls[0].url, "/api/sessions/sid/messages?ack=1");
  await api.createSession("new", true, { kind: "triage", continues: "order-a", allow_new_from_active: true });
  assert.equal(calls[1].allow_new_from_active, true);
  assert.equal(calls[1].continues, "order-a");
});

test("work timestamps use unified local YYYY-MM-DD HH:mm display with timezone offset in tooltip helper", async () => {
  const { formatTime, formatTimeWithZone } = await client();
  assert.equal(formatTime("2026-12-25T11:29:06+00:00", "Asia/Shanghai", false), "2026-12-25 19:29");
  assert.equal(formatTime("2026-12-25T11:29:06+00:00", "Asia/Shanghai", true), "2026-12-25 19:29:06");
  const tooltip = formatTimeWithZone("2026-12-25T11:29:06+00:00", "Asia/Shanghai", true);
  assert.match(tooltip, /2026-12-25 19:29:06/);
  assert.match(tooltip, /GMT\+8/);
});
