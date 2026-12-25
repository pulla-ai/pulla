import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const srcPath = new URL("../src/utils/connectorImport.ts", import.meta.url);
const transpiled = ts.transpileModule(readFileSync(srcPath, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText;
const { parseConnectorImport } = await import(`data:text/javascript;base64,${Buffer.from(transpiled).toString("base64")}`);

test("parseConnectorImport extracts Feishu mcpServers JSON with Bearer prefix and strips secret from safe headers", () => {
  const raw = JSON.stringify({
    mcpServers: {
      "srm-supplier-collaboration": {
        type: "http",
        url: "https://xwmwq1b8e6.feishuapp.com/app/app_17m0ce1hav9/openapi/mcp",
        headers: {
          Authorization: "Bearer secret_token_abc123",
          "X-Tenant": "acme",
        },
      },
    },
  });
  const parsed = parseConnectorImport(raw);
  assert.equal(parsed.kind, "mcp");
  assert.equal(parsed.slug, "srm-supplier-collaboration");
  assert.equal(parsed.host, "xwmwq1b8e6.feishuapp.com");
  assert.equal(parsed.allowInsecureHttp, false);
  assert.deepEqual(parsed.safeHeaders, { "X-Tenant": "acme" });
  assert.deepEqual(parsed.credentialFields, ["access_token"]);
  assert.deepEqual(parsed.authSchema, [{ key: "access_token", header: "Authorization", prefix: "Bearer " }]);
  assert.deepEqual(parsed.testCredentials, { access_token: "secret_token_abc123" });
});

test("parseConnectorImport parses cURL with Bearer token and redacts sensitive body fields", () => {
  const raw = `curl -X POST 'https://erp.example.com/api/v1/orders?status=open' \\
    -H 'Authorization: Bearer tok_live_999' \\
    -H 'Content-Type: application/json' \\
    -d '{"company":"ACME","api_secret":"should_hide"}'`;
  const parsed = parseConnectorImport(raw);
  assert.equal(parsed.kind, "curl");
  assert.equal(parsed.method, "POST");
  assert.equal(parsed.host, "erp.example.com");
  assert.equal(parsed.endpoint, "/api/v1/orders?status=open");
  assert.deepEqual(parsed.credentialFields, ["access_token"]);
  assert.deepEqual(parsed.credentialHeaders, { Authorization: { field: "access_token", prefix: "Bearer " } });
  assert.deepEqual(parsed.testCredentials, { access_token: "tok_live_999" });
  assert.ok(!parsed.bodyPreview.includes("should_hide"));
  assert.ok(parsed.bodyPreview.includes("ACME"));
});

test("parseConnectorImport rejects empty or unrecognized text", () => {
  assert.throws(() => parseConnectorImport(""), /粘贴/);
  assert.throws(() => parseConnectorImport("hello world"), /未识别/);
});


test("a field containing auth or token can be an ordinary business input", () => {
  const fields = { author: "Alice", delivery_token: "D-41", nested: { password: "private" } };
  const parsed = parseConnectorImport("curl -X POST https://erp.example.com -d '" + JSON.stringify(fields) + "'");
  assert.deepEqual(JSON.parse(parsed.bodyPreview), { ...fields, nested: { password: "[已隐藏]" } });
});
