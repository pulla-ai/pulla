import { t } from "./i18n";

export type PhysicalType = "string" | "number" | "integer" | "boolean" | "json" | "file";
export interface Parameter {
  name: string; label: string; description?: string; type: PhysicalType; required?: boolean; default?: any;
}
export interface Capability {
  name: string; title: string; description: string; kind: "capture" | "action"; driver: string;
  default_output_file: string; param_schema: Parameter[]; spec: Record<string, any>; verified_at?: string;
}
export interface System {
  id: string; slug: string; name: string; test_system?: boolean; description: string; allowed_hosts: string[]; credential_slot: string;
  credential_fields: string[]; personal_credential_fields: string[]; base_url_test: string; base_url_prod: string; capability_count?: number; verified_count?: number;
  credentials: Record<string, { keys: string[]; configured: boolean }>; capabilities: Capability[];
}
export interface Directory { personal_credentials?: boolean; more?: boolean; total?: number; connectors: System[]; ungrouped: Capability[] }
export interface ConnectorBindingChange { name: string; spec: Record<string, any>; output?: string }
export function paramTypes(): Record<PhysicalType, string> {
  return {
    string: t("connector.typeString"),
    number: t("connector.typeNumber"),
    integer: t("connector.typeInteger"),
    boolean: t("connector.typeBoolean"),
    json: t("connector.typeJson"),
    file: t("connector.typeFile"),
  };
}
export function paramTypeLabel(type: PhysicalType): string {
  return paramTypes()[type] || type;
}
export const drivers: Record<string, string> = { http_declarative: "HTTP", python_isolated: "Python", mcp_sealed: "MCP" };
export const path = (cid: string, name?: string) => "/api/connectors/" + encodeURIComponent(cid) +
  (name ? "/capabilities/" + encodeURIComponent(name) : "");
export function defaultValues(fields: Parameter[]) {
  return Object.fromEntries(fields.filter(f => f.default != null).map(f => [f.name, f.default]));
}

// Both connector editors translate a parsed cURL into the same reusable capability.
export function httpFromCurl(parsed: Record<string, any>, system: System, kind: Capability["kind"]) {
  const built = parsed.spec;
  const url: string = built.test[kind === "capture" ? "capture" : "execute"];
  const base = [system.base_url_test, system.base_url_prod].filter(Boolean)
    .map(v => v.replace(/\/+$/, "")).find(v => url === v || url.startsWith(v + "/"));
  const headers = { ...built.headers };
  for (const [name, key] of Object.entries(built.credential_headers || {})) headers[name] = "${cred." + key + "}";
  const sample = { ...parsed.sample?.scope, ...parsed.sample?.proposal };
  const fields: Parameter[] = (built.parameters || []).map((name: string) => {
    const value = sample[name];
    const type = typeof value === "number" ? "number" : typeof value === "boolean" ? "boolean" :
      value != null && typeof value === "object" ? "json" : "string";
    return { name, label: name, type, required: true };
  });
  return { fields, spec: { endpoint: base ? url.slice(base.length) || "/" : url, method: built.method,
    headers, ...(built.body_template === undefined ? {} : {body_template: built.body_template}) } };
}
