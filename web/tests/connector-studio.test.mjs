import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const helperSource = readFileSync(new URL("../src/utils/connectorStudioEntry.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(helperSource, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
}).outputText;

const { resolveStudioEntry, studioHistory } = await import(
  `data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`
);

test("ConnectorStudio ?new=1 reuses the newest empty unbound session and avoids binding existing connectors", () => {
  const sessions = [
    { id: "s-bound", title: "ERP", connector_id: "c-erp", has_user_messages: true },
    { id: "s-empty", title: "Connector Studio", connector_id: null, has_user_messages: false },
  ];
  assert.deepEqual(resolveStudioEntry(sessions, { new: "1" }), {
    kind: "open",
    sessionId: "s-empty",
  });
});

test("ConnectorStudio ?new=1 creates a fresh unbound session when newest unbound session already has user messages", () => {
  const sessions = [
    { id: "s-used", title: "Connector Studio", connector_id: null, has_user_messages: true },
    { id: "s-old-empty", title: "Connector Studio", connector_id: null, has_user_messages: false },
  ];
  assert.deepEqual(resolveStudioEntry(sessions, { new: "1" }), {
    kind: "create",
    connector: "",
  });

  const onlyBound = [
    { id: "s-bound", title: "ERP", connector_id: "c-erp", has_user_messages: false },
  ];
  assert.deepEqual(resolveStudioEntry(onlyBound, { new: "1" }), {
    kind: "create",
    connector: "",
  });
});

test("new system preserves an unbound chat with uploaded files but no messages", () => {
  const draft = { id: "files", connector_id: null, has_user_messages: false, has_uploads: true };
  assert.deepEqual(resolveStudioEntry([draft], { new: "1" }), { kind: "create", connector: "" });
});

test("ConnectorStudio ?connector=<id> resumes matching session or creates a bound one", () => {
  const sessions = [
    { id: "s-new", title: "Connector Studio", connector_id: null, has_user_messages: false },
    { id: "s-erp-latest", title: "ERP", connector_id: "c-erp", has_user_messages: true },
    { id: "s-erp-old", title: "ERP", connector_id: "c-erp", has_user_messages: true },
  ];
  assert.deepEqual(resolveStudioEntry(sessions, { connector: "c-erp" }), {
    kind: "open",
    sessionId: "s-erp-latest",
  });
  assert.deepEqual(resolveStudioEntry(sessions, { connector: "c-crm" }), {
    kind: "create",
    connector: "c-crm",
  });
});

test("switching back resumes the last chat for that system, even with duplicate titles", () => {
  const sessions = [
    { id: "a2", title: "Sales", connector_id: "a", first_message: "Returns" },
    { id: "b", title: "Sales", connector_id: "b", first_message: "Stock" },
    { id: "a1", title: "Sales", connector_id: "a", first_message: "Orders" },
    { id: "draft", title: "Connector Studio", connector_id: null, has_user_messages: true },
  ];
  assert.deepEqual(studioHistory(sessions, "a").map(s => s.first_message), ["Returns", "Orders"]);
  assert.deepEqual(studioHistory(sessions, "").map(s => s.id), ["draft"]);
  assert.deepEqual(resolveStudioEntry(sessions, { connector: "a" }, "a1"), { kind: "open", sessionId: "a1" });
  assert.deepEqual(resolveStudioEntry(sessions, { connector: "a" }, "b"), { kind: "open", sessionId: "a2" });
  assert.deepEqual(resolveStudioEntry(sessions, { connector: "a" }, "gone"), { kind: "open", sessionId: "a2" });
});

test("EnterpriseConnectors topbar CTA opens ?new=1 while connector detail CTA opens ?connector=<id>", () => {
  const vue = readFileSync(new URL("../src/components/connectors/EnterpriseConnectors.vue", import.meta.url), "utf8");
  assert.match(vue, /path:\s*['"]\/admin\/connectors\/studio['"],\s*query:\s*\{\s*new:\s*['"]1['"]\s*\}/);
  assert.match(vue, /path:\s*['"]\/admin\/connectors\/studio['"],\s*query:\s*\{\s*connector:\s*system\.id\s*\}/);
  assert.doesNotMatch(vue, /<aside[\s\S]*?<button class="btn primary sm"[^>]*@click="config\(\)"/);
});
