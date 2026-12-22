/**
 * Client-side safe parser for raw mcpServers JSON and cURL commands.
 * Extracts credentials strictly in memory so they can be sent directly to
 * Pulla's encrypted test credential slot, while generating a 100% redacted
 * summary for the chat session.
 */

export interface AuthSchemaMapping {
  key: string;
  header: string;
  prefix?: string;
}

export interface ParsedMcpImport {
  kind: "mcp";
  slug: string;
  name: string;
  transport: "http" | "sse" | "stdio";
  url: string;
  baseUrl: string;
  host: string;
  allowInsecureHttp: boolean;
  command: string;
  args: string[];
  safeHeaders: Record<string, string>;
  credentialFields: string[];
  authSchema: AuthSchemaMapping[];
  testCredentials: Record<string, string>;
}

export interface ParsedCurlImport {
  kind: "curl";
  slug: string;
  name: string;
  method: string;
  url: string;
  baseUrl: string;
  endpoint: string;
  host: string;
  allowInsecureHttp: boolean;
  safeHeaders: Record<string, string>;
  credentialFields: string[];
  credentialHeaders: Record<string, { field: string; prefix?: string }>;
  testCredentials: Record<string, string>;
  bodyPreview: string;
}

export type ParsedConnectorImport = ParsedMcpImport | ParsedCurlImport;

const SENSITIVE_HEADER_RE = /^(?:authorization|cookie|x-api-key|api-key|x-auth-token|x-access-token|x-token|token)$/i;
const SENSITIVE_SUB_RE = /(?:token|secret|password|passwd|api[_-]?key|auth)/i;
const PREFIX_RE = /^(Bearer|Basic|Token|ApiKey)\s+(.+)$/i;

function slugify(raw: string, fallback = "external-system"): string {
  const cleaned = String(raw || "")
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);
  if (!cleaned) return fallback;
  return /^[a-z]/.test(cleaned) ? cleaned : "sys-" + cleaned.slice(0, 44);
}

function fieldNameForHeader(header: string, used: Set<string>): string {
  const lower = header.toLowerCase();
  let base =
    lower === "authorization"
      ? "access_token"
      : lower === "cookie"
        ? "cookie"
        : lower.replace(/^x-/, "").replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "") || "token";
  if (!/^[a-z]/.test(base)) base = "cred_" + base;
  let candidate = base;
  let idx = 2;
  while (used.has(candidate)) {
    candidate = `${base}_${idx++}`;
  }
  used.add(candidate);
  return candidate;
}

function splitHeaderSecret(header: string, value: string): { sensitive: boolean; prefix: string; secret: string } {
  const trimmed = String(value || "").trim();
  const isSensitive =
    SENSITIVE_HEADER_RE.test(header) ||
    SENSITIVE_SUB_RE.test(header) ||
    PREFIX_RE.test(trimmed);
  if (!isSensitive || !trimmed) {
    return { sensitive: false, prefix: "", secret: "" };
  }
  const match = PREFIX_RE.exec(trimmed);
  if (match) {
    const scheme = match[1];
    const normalizedScheme =
      scheme.toLowerCase() === "bearer"
        ? "Bearer"
        : scheme.toLowerCase() === "basic"
          ? "Basic"
          : scheme;
    return { sensitive: true, prefix: `${normalizedScheme} `, secret: match[2].trim() };
  }
  return { sensitive: true, prefix: "", secret: trimmed };
}

function parseUrlParts(rawUrl: string): { baseUrl: string; endpoint: string; host: string; allowInsecureHttp: boolean } {
  const u = new URL(rawUrl);
  if (u.protocol !== "https:" && u.protocol !== "http:") {
    throw new Error("仅支持 http:// 或 https:// 地址");
  }
  return {
    baseUrl: `${u.protocol}//${u.host}`,
    endpoint: `${u.pathname}${u.search}` || "/",
    host: u.hostname.toLowerCase(),
    allowInsecureHttp: u.protocol === "http:",
  };
}

function parseMcpJson(raw: string): ParsedMcpImport | null {
  const trimmed = raw.trim();
  if (!trimmed.startsWith("{")) return null;
  let parsed: any;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== "object") return null;

  let serverKey = "";
  let entry: any = null;
  if (parsed.mcpServers && typeof parsed.mcpServers === "object" && !Array.isArray(parsed.mcpServers)) {
    const keys = Object.keys(parsed.mcpServers);
    if (!keys.length) throw new Error("mcpServers 中没有配置任何服务");
    serverKey = keys[0];
    entry = parsed.mcpServers[serverKey];
  } else if (typeof parsed.url === "string" || typeof parsed.command === "string") {
    serverKey = String(parsed.name || parsed.slug || "");
    entry = parsed;
  } else {
    return null;
  }
  if (!entry || typeof entry !== "object") {
    throw new Error("MCP 服务配置必须是 JSON 对象");
  }

  const rawType = String(entry.type || entry.transport || "").toLowerCase();
  const url = String(entry.url || "").trim();
  const command = String(entry.command || "").trim();
  const args = Array.isArray(entry.args) ? entry.args.map(String) : [];

  let transport: "http" | "sse" | "stdio" = "http";
  if (rawType === "sse") transport = "sse";
  else if (rawType === "stdio" || (!url && command)) transport = "stdio";
  else transport = "http";

  let host = "";
  let baseUrl = "";
  let allowInsecureHttp = false;
  if (transport !== "stdio") {
    if (!url) throw new Error("HTTP/SSE MCP 配置缺少 url 字段");
    const parts = parseUrlParts(url);
    host = parts.host;
    baseUrl = parts.baseUrl;
    allowInsecureHttp = parts.allowInsecureHttp;
  }

  const slug = slugify(serverKey || host.split(".")[0] || "mcp-service", "mcp-service");
  const name = serverKey || slug;

  const safeHeaders: Record<string, string> = {};
  const credentialFields: string[] = [];
  const authSchema: AuthSchemaMapping[] = [];
  const testCredentials: Record<string, string> = {};
  const used = new Set<string>();

  const headersObj = entry.headers && typeof entry.headers === "object" ? entry.headers : {};
  for (const [hKey, hVal] of Object.entries(headersObj)) {
    const header = String(hKey).trim();
    const val = String(hVal ?? "").trim();
    if (!header || !val) continue;
    const split = splitHeaderSecret(header, val);
    if (split.sensitive) {
      const field = fieldNameForHeader(header, used);
      credentialFields.push(field);
      authSchema.push({ key: field, header, ...(split.prefix ? { prefix: split.prefix } : {}) });
      testCredentials[field] = split.secret;
    } else {
      safeHeaders[header] = val;
    }
  }

  return {
    kind: "mcp",
    slug,
    name,
    transport,
    url,
    baseUrl,
    host,
    allowInsecureHttp,
    command,
    args,
    safeHeaders,
    credentialFields,
    authSchema,
    testCredentials,
  };
}

function tokenizeShell(input: string): string[] {
  const normalized = input.replace(/\\\r?\n/g, " ");
  const tokens: string[] = [];
  let cur = "";
  let quote: "'" | '"' | null = null;
  for (let i = 0; i < normalized.length; i++) {
    const ch = normalized[i];
    if (quote) {
      if (ch === "\\" && quote === '"' && i + 1 < normalized.length) {
        cur += normalized[++i];
      } else if (ch === quote) {
        quote = null;
      } else {
        cur += ch;
      }
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
    } else if (/\s/.test(ch)) {
      if (cur) {
        tokens.push(cur);
        cur = "";
      }
    } else if (ch === "\\" && i + 1 < normalized.length) {
      cur += normalized[++i];
    } else {
      cur += ch;
    }
  }
  if (cur) tokens.push(cur);
  return tokens;
}

function parseCurlCommand(raw: string): ParsedCurlImport | null {
  const trimmed = raw.trim();
  if (!/^curl\b/i.test(trimmed)) return null;
  const tokens = tokenizeShell(trimmed);
  let method = "";
  let url = "";
  const rawHeaders: [string, string][] = [];
  let dataBody = "";

  for (let i = 1; i < tokens.length; i++) {
    const tok = tokens[i];
    if ((tok === "-X" || tok === "--request") && i + 1 < tokens.length) {
      method = tokens[++i].toUpperCase();
    } else if ((tok === "-H" || tok === "--header") && i + 1 < tokens.length) {
      const line = tokens[++i];
      const sep = line.indexOf(":");
      if (sep > 0) rawHeaders.push([line.slice(0, sep).trim(), line.slice(sep + 1).trim()]);
    } else if ((tok === "-d" || tok === "--data" || tok === "--data-raw" || tok === "--data-binary") && i + 1 < tokens.length) {
      dataBody = tokens[++i];
      if (!method) method = "POST";
    } else if ((tok === "-b" || tok === "--cookie") && i + 1 < tokens.length) {
      rawHeaders.push(["Cookie", tokens[++i]]);
    } else if (!tok.startsWith("-") && /^https?:\/\//i.test(tok) && !url) {
      url = tok;
    }
  }
  if (!url) throw new Error("cURL 中未找到 http:// 或 https:// 请求地址");
  if (!method) method = "GET";

  const parts = parseUrlParts(url);
  const slug = slugify(parts.host.split(".")[0] || "api-connector", "api-connector");
  const safeHeaders: Record<string, string> = {};
  const credentialFields: string[] = [];
  const credentialHeaders: Record<string, { field: string; prefix?: string }> = {};
  const testCredentials: Record<string, string> = {};
  const used = new Set<string>();

  for (const [header, val] of rawHeaders) {
    if (!header || !val) continue;
    const split = splitHeaderSecret(header, val);
    if (split.sensitive) {
      const field = fieldNameForHeader(header, used);
      credentialFields.push(field);
      credentialHeaders[header] = { field, ...(split.prefix ? { prefix: split.prefix } : {}) };
      testCredentials[field] = split.secret;
    } else {
      safeHeaders[header] = val;
    }
  }

  let bodyPreview = "";
  if (dataBody) {
    try {
      const obj = JSON.parse(dataBody);
      if (obj && typeof obj === "object" && !Array.isArray(obj)) {
        const redacted: Record<string, unknown> = {};
        for (const [k, v] of Object.entries(obj)) {
          redacted[k] = SENSITIVE_SUB_RE.test(k) ? "[已隐藏]" : v;
        }
        bodyPreview = JSON.stringify(redacted, null, 2).slice(0, 1200);
      } else {
        bodyPreview = dataBody.slice(0, 600);
      }
    } catch {
      bodyPreview = dataBody.slice(0, 600);
    }
  }

  return {
    kind: "curl",
    slug,
    name: parts.host,
    method,
    url,
    baseUrl: parts.baseUrl,
    endpoint: parts.endpoint,
    host: parts.host,
    allowInsecureHttp: parts.allowInsecureHttp,
    safeHeaders,
    credentialFields,
    credentialHeaders,
    testCredentials,
    bodyPreview,
  };
}

export function parseConnectorImport(raw: string): ParsedConnectorImport {
  const text = String(raw || "").trim();
  if (!text) throw new Error("请粘贴 mcpServers JSON 或 cURL 命令");
  const mcp = parseMcpJson(text);
  if (mcp) return mcp;
  const curl = parseCurlCommand(text);
  if (curl) return curl;
  throw new Error("未识别为有效的 mcpServers JSON 或 cURL 命令");
}
