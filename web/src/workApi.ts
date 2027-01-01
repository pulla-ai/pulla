import { request } from "./api";
import type { Parameter } from "./connectors";
import type { ParentChainNode, SubOrderStepState, OrderOutcome } from "./types/work";
import type { StepActionParams } from "./utils/manualProposal";
export type { ParentChainNode, SubOrderStepState } from "./types/work";
export type { BoundPreviewItem, StepActionParams } from "./utils/manualProposal";
import { locale, t, type MessageKey } from "./i18n";
import {
  buildActionPreviewRows,
  type ActionPreviewRow,
  type ParameterSource,
} from "./utils/actionPreview";
export type { ActionPreviewRow, ParameterSource } from "./utils/actionPreview";

const domainKeys: Record<string, MessageKey> = {
  general: "work.domain.general",
  support: "work.domain.support",
  ops: "work.domain.ops",
  operations: "work.domain.ops",
  finance: "work.domain.finance",
  legal: "work.domain.legal",
  procurement: "work.domain.procurement",
  purchasing: "work.domain.procurement",
  hr: "work.domain.hr",
  ecommerce: "work.domain.ecommerce",
  marketing: "work.domain.marketing",
  sales: "work.domain.sales",
  data: "work.domain.data",
  customer: "work.domain.customer",
  customer_service: "work.domain.customer_service",
  customer_success: "work.domain.customer_success",
  supply: "work.domain.supply",
  supply_chain: "work.domain.supply",
  logistics: "work.domain.logistics",
  warehouse: "work.domain.warehouse",
  inventory: "work.domain.warehouse",
  factory: "work.domain.factory",
  manufacturing: "work.domain.factory",
  product: "work.domain.product",
  engineering: "work.domain.engineering",
  rnd: "work.domain.engineering",
  r_d: "work.domain.engineering",
  compliance: "work.domain.compliance",
  admin: "work.domain.admin",
  administration: "work.domain.admin",
  security: "work.domain.security",
  quality: "work.domain.quality",
  qa: "work.domain.quality",
  research: "work.domain.research",
  design: "work.domain.design",
  brand: "work.domain.brand",
  it: "work.domain.it",
  management: "work.domain.management",
  demo: "work.domain.demo",
};
export function domainText(code?: string) {
  const trimmed = (code || "").trim();
  if (!trimmed) return t("work.domain.general");
  const normalized = trimmed.toLowerCase().replace(/[\s-]+/g, "_");
  const key = domainKeys[normalized];
  return typeof key === "string" ? t(key) : trimmed;
}

export function visibleTemplateTags(domain?: string, tags?: readonly string[] | null): string[] {
  if (!tags?.length) return [];
  const seen = new Set<string>();
  const rawDomain = (domain || "").trim().toLowerCase();
  const labelDomain = domainText(domain).trim().toLowerCase();
  if (rawDomain) seen.add(rawDomain);
  if (labelDomain) seen.add(labelDomain);
  const out: string[] = [];
  for (const rawTag of tags) {
    const clean = String(rawTag || "").trim();
    if (!clean) continue;
    const key = clean.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(clean);
  }
  return out;
}

export interface Field {
  name: string;
  label: string;
  type: string;
  required?: boolean;
  default?: unknown;
  options?: string[];
}
export interface TemplateLampPreview {
  sub_kind?: string;
  sub_title?: string;
  id: string;
  label: string;
  kind: string;
  confirm?: boolean;
  optional?: boolean;
  stoppable?: boolean;
  expected_files?: string[];
}
export function routeLabel(label: string, steps?: number) {
  const name = label.replace(/\s*[\uFF08(]\d+\s*(?:\u6B65|\u8282\u70B9|steps?)[\uFF09)]\s*$/i, "");
  if (steps === undefined) return name;
  return steps === 1
    ? t("work.routeStepSingle", { name, count: steps })
    : t("work.routeSteps", { name, count: steps });
}

export interface CapabilitySource {
  step: string;
  step_label: string;
  handler: string;
  kind: string;
  connector_tool?: string;
  system?: string;
  title: string;
}
export interface CatalogueItem {
  capability_sources?: CapabilitySource[];
  connector_unverified?: boolean;
  visibility?: 'enterprise_archive' | 'private';
  tags?: string[]; route_lengths?: Record<string,number>;
  connector_names?: string[];
  kind: string;
  title: string;
  domain: string;
  version: number;
  trigger_hint?: string;
  route_count?: number;
  route_labels?: Record<string, string>;
  default_route_label?: string;
  lamps?: TemplateLampPreview[];
  opening_fields: Field[];
}
export interface OpeningInput {
  allow_new_from_active?: boolean;
  kind: string;
  intent?: string;
  scope?: Record<string, unknown>;
  continues?: string;
  continues_kind?: string;
}
export function openingLocation(template: Pick<CatalogueItem, "kind" | "title"> & Partial<CatalogueItem>, parent?: OrderBrief) {
  return {
    path: "/chat/new",
    query: { template: template.kind, ...(parent ? { continues: parent.order_id, continues_kind: parent.kind } : {}) },
    state: { openingTemplate: JSON.stringify({ kind: template.kind, title: template.title, opening_fields: template.opening_fields || [] }) },
  };
}
export interface Collaborator {
  actor: string;
  is_admin: boolean;
  is_self: boolean;
}
export interface OrderBrief {
  kind: string;
  order_id: string;
  intent: string;
  subject?: string;
  status?: string;
  owner?: string;
}
export interface WorkCard {
  capability_sources?: CapabilitySource[];
  pending_slots?: WorkCard[];
  session_id?: string;
  runtime_readiness?: { system: string; code: string; count: number }[];
  allow_new_from_active?: boolean;
  workspace_files?: string[];
  version?: number;
  visibility?: "enterprise_archive" | "private";
  opening_fields?: Field[];
  ready?: boolean;
  missing_fields?: { name: string; label: string }[];
  draft_scope?: Record<string, unknown>;
  brief?: string;
  domain?: string;
  type: string;
  id: string;
  card_id?: string;
  draft_id?: string;
  optional_steps?: string[];
  confirm_steps?: string[];
  action_steps?: string[];
  note?: string;
  kind?: string;
  title?: string;
  intent?: string;
  scope?: Record<string, unknown>;
  goal?: string;
  route_type?: string;
  routes?: Record<string, string[]>;
  route_labels?: Record<string, string>;
  labels?: Record<string, string>;
  steps?: string[];
  expected_files?: Record<string, string[]>;
  choices?: { value: string; label: string }[];
  step?: string;
  reason?: string;
  required_step?: boolean;
  revision?: number;
  order_id?: string;
  continues?: OrderBrief;
  slot?: string;
  environment?: "test" | "prod";
  keys?: string[];
  configured_keys?: string[];
  description?: string;
}
export interface ReceiptSelection {
  simulate_supplements?: boolean;
  receipt_ids?: string[];
  confirm_stale_receipt?: boolean;
  stale_receipt_note?: string;
}
export interface Artifact {
  original_filename?: string;
  handler?: string;
  receipt_id?: string;
  file_source?: "supplemental";
  generated_summary?: boolean;
  filename: string;
  sha256: string;
  size?: number;
  type?: string;
}
export interface StepVerification {
  source: "external_api" | "manual_verification";
  has_api_receipt: boolean;
  request_id?: string;
  external_ref?: string | null;
  verified_by?: string;
  verified_at?: string;
  note?: string;
  statement?: string;
}
export interface EvidenceTimeFields {
  recorded_at?: string;
  recorded_revision?: number;
  dispatched_revision?: number;
  captured_at?: string;
  sent_at?: string;
  executed_at?: string;
  reconciled_at?: string;
  later_status?: "pending" | "replaced" | "removed";
}
export interface OriginalReceipt extends EvidenceTimeFields {
  connector_tool?: string;
  protocol_error?: boolean;
  newer_receipt_id?: string;
  body_changed?: boolean;
  stale_upstream?: boolean;
  baseline_revision?: number;
  dispatched_revision?: number;
  related_request_id?: string;
  receipt_id: string;
  request_id: string;
  kind: "action" | "capture";
  handler: string;
  capability_title: string;
  by: string;
  adopted: boolean;
  provenance: "system_issued" | "manual_verified";
  files: Artifact[];
  sha256: string;
  raw_body: unknown;
  truncated?: boolean;
  stored_bytes?: number;
  raw_encoding?: "base64";
  http_status?: number | null;
}
export interface StepCapability {
  handler: string;
  kind: "capture" | "action";
  title?: string;
  connector_tool?: string;
  connector_name?: string;
  action_params?: StepActionParams | null;
}
export interface StepExecution {
  request_id?: string;
  handler?: string;
  capability_title?: string;
  kind?: "capture" | "action";
  status?: string;
  confirmation_mode?: "manual" | "full_auto" | "step_authorized";
  by?: string;
  recorded_at?: string;
  executed_at?: string;
  files?: { filename: string; sha256: string }[];
}
export interface Lamp extends EvidenceTimeFields {
  can_close_without_write?: boolean;
  id: string;
  label: string;
  description: string;
  state: string;
  kind: string;
  provenance?: "system_issued" | "modified_receipt" | "manual_verified" | "self_reported" | "sub_order" | null;
  verification?: StepVerification | null;
  receipts?: OriginalReceipt[];
  receipt_ids?: string[];
  original_receipt_ids?: string[];
  receipt_modified?: boolean;
  stale_receipt_adopted?: boolean;
  stale_receipt_ids?: string[];
  stale_receipt_note?: string;
  modification_note?: string;
  action_params?: StepActionParams | null;
  capabilities?: StepCapability[];
  ready_reads?: { handler: string }[];
  executions?: StepExecution[];
  write_count?: number;
  locks_upstream?: boolean;
  step_open?: boolean;
  step_auto_active?: boolean;
  step_auto_by?: string;
  sub_order?: SubOrderStepState;
  is_fallback?: boolean;
  optional: boolean;
  stoppable: boolean;
  waiting_confirm: boolean;
  needs_confirm: boolean;
  missing: string;
  summary?: string;
  receipt_summary?: string;
  evidence: Record<string, unknown>;
  files: Artifact[];
  skip_reason?: string;
  expected_files?: string[];
  confirmed_by?: string;
  confirmation_mode?: "manual" | "full_auto" | "step_authorized" | null;
  skill?: string;
  prompt?: string;
  method?: { skill: string; hint: string };
}
export interface Order {
  post_archive_updates?: { message_count: number; latest_at: string };
  outcome?: OrderOutcome;
  parent_chain?: ParentChainNode[];
  popped_from_sub_order?: { subject: string; parent_subject: string; step_label: string };
  result_summary?: string;
  result_conclusion?: string;
  transport_summary?: string;
  result_summary_step?: string | null;
  last_source_at?: string;
  external_attempt_count?: number;
  external_adopted_count?: number;
  external_error_count?: number;
  kind: string;
  title: string;
  intent: string;
  subject?: string;
  order_id: string;
  visibility?: "enterprise_archive" | "private" | string;
  status: string;
  revision: number;
  current_revision?: number;
  historical?: boolean;
  can_write?: boolean;
  can_approve?: boolean;
  owner?: string;
  role?: "owner" | "enterprise" | string;
  origin_session_id?: string;
  has_dialogue?: boolean;
  continues?: OrderBrief;
  continued_by?: OrderBrief[];
  last_confirmed_at?: string | null;
  template_version: number;
  external_write_count?: number;
  external_receipt_count?: number;
  external_unadopted_count?: number;
  external_attempted?: boolean;
  last_external_write?: string;
  goal_met: boolean;
  next: string;
  frozen?: EvidenceTimeFields & { step: string; request?: string; by?: string; confirmation_mode?: "manual" | "full_auto" | "step_authorized"; message: string };
  last_cascade?: {
    revision: number;
    prev_revision: number;
    step: string;
    step_label: string;
    cleared: string[];
    cleared_labels: string[];
    action: string;
    reason?: string;
  } | null;
  unresolved_receipts?: (EvidenceTimeFields & {
    step: string; request: string; receipt_id?: string; sent_at?: string;
    status: "unresolved" | "received" | "done" | "failed" | "absent";
    provenance?: string; files?: Artifact[]; resolved_at?: string;
    verified_by?: string; verified_at?: string; note?: string;
    verification?: StepVerification | null;
  })[];
  steps: Lamp[];
  closed_steps: Lamp[];
  not_reached_steps: Lamp[];
  recommended_skills?: string[];
  preview?: {
    step: string;
    token: string;
    handler?: string;
    capability_title?: string;
    keep_open?: boolean;
    prepared: Record<string, unknown> & {
      parameters?: Parameter[];
      editable?: string[];
      field_sources?: Record<string, ParameterSource>;
    };
    previous_values?: Record<string, unknown>;
    parameter_sources?: Record<string, ParameterSource>;
    order_revision?: number;
    target?: { system: string; identifier: string };
    snapshot_metadata?: EvidenceTimeFields;
    current_snapshot?: Record<string, unknown> | null;
    prior_executions?: PriorExecutions | null;
  };
  history_count?: number;
}
export interface LedgerLamp {
  id: string;
  label: string;
  kind: string;
  state: string;
  waiting_confirm?: boolean;
  optional?: boolean;
}
export interface SearchMatch {
  source: "lamp" | "file" | "intent";
  step?: string;
  label: string;
  filename?: string;
  snippet: string;
}
export interface LedgerRow {
  read_only_completion?: boolean;
  outcome?: OrderOutcome;
  tags?: string[]; opening_values?: Record<string,unknown>;
  kind: string;
  title?: string;
  order_id: string;
  version: number;
  owner: string;
  role?: string;
  intent: string;
  subject?: string;
  result_summary?: string;
  result_conclusion?: string;
  transport_summary?: string;
  result_summary_step?: string | null;
  last_source_at?: string;
  external_receipt_count?: number;
  external_attempt_count?: number;
  external_adopted_count?: number;
  external_error_count?: number;
  external_unadopted_count?: number;
  confirmed_by?: string | null;
  confirmation_mode?: "manual" | "full_auto" | "step_authorized" | null;
  confirmation_event?: string | null;
  continues_summary?: string | null;
  continued_count?: number;
  domain: string;
  status: string;
  updated: string;
  revision?: number;
  lamps?: LedgerLamp[];
  lit_count?: number;
  done_count?: number;
  skipped_count?: number;
  total_count?: number;
  can_write?: boolean;
  can_approve?: boolean;
  can_delete?: boolean;
  origin_session_id?: string;
  origin_session_alive?: boolean;
  matches?: SearchMatch[];
}
export interface PriorExecutions {
  count: number;
  summary: string;
  at: string;
}

export function progressText(done: number, skipped: number, total: number) {
  return skipped
    ? t("work.progressWithSkipped", { done, skipped, total })
    : t("work.progress", { done, total });
}
export interface DialogueLine {
  seq?: number;
  role: "user" | "assistant";
  text: string;
  created_at?: string;
}
export interface WorkDialogue {
  title: string;
  items: DialogueLine[];
  archived: boolean;
  saved_at?: string;
}
export interface SheetWindow {
  offset?: number;
  column?: number;
  find?: string;
  header_row?: string[] | null;
  row_numbers?: number[];
  next_offset?: number | null;
  next_column?: number | null;
  sheets?: string[];
  sheet?: string;
}
export interface ArtifactTextPage extends SheetWindow {
  sha256: string;
  size: number;
  kind: string;
  binary: boolean;
  text: string;
  next_offset: number | null;
  sheets?: string[];
  sheet?: string;
  rows?: string[][];
  truncated?: boolean;
  formula_cached_values?: boolean;
}

export const post = <T>(path: string, body: unknown = {}) =>
  request<T>(path, { method: "POST", body: JSON.stringify(body) });
export const del = <T>(path: string) => request<T>(path, { method: "DELETE" });

export const orderPath = (kind: string, oid: string) =>
  "/api/work/" + encodeURIComponent(kind) + "/" + encodeURIComponent(oid);
const ledgerRoot = (kind: string, oid: string) =>
  "/api/ledger/" + encodeURIComponent(kind) + "/" + encodeURIComponent(oid);
export const sharePath = (kind: string, oid: string) => ledgerRoot(kind, oid) + "/share";
export const notifyColleague = (order: Order, recipient: string) =>
  post<{ sent: boolean }>(ledgerRoot(order.kind, order.order_id) + "/handoff", { recipient, revision: order.revision });
const subOrderPath = (order: Pick<Order, "kind" | "order_id">, step: string) =>
  orderPath(order.kind, order.order_id) + "/steps/" + encodeURIComponent(step);
export const spawnSubOrder = (order: Order, step: string, scope: Record<string, unknown>, session_id?: string) =>
  post<{ parent: Order; child: Order; reused: boolean; focus?: Order }>(subOrderPath(order, step) + "/spawn-sub-order", { scope, session_id });
export const attachSubOrder = (order: Order, step: string, child: Pick<Order, "kind" | "order_id">, session_id?: string) =>
  post<Order>(subOrderPath(order, step) + "/attach-sub-order", { child_kind: child.kind, child_order_id: child.order_id, session_id });
export const listAttachableSubOrders = (order: Order, step: string, q = "", offset = 0) =>
  request<{ items: LedgerRow[]; total: number }>(subOrderPath(order, step) + "/attachable-sub-orders?" + new URLSearchParams({ q, offset: String(offset), limit: "10" }));
export const focusSessionWork = (sid: string, kind: string, order_id: string) =>
  post<Order>("/api/sessions/" + encodeURIComponent(sid) + "/focus-work", { kind, order_id });
export const ledgerHistoryPath = (kind: string, oid: string) =>
  "/api/ledger/" + encodeURIComponent(kind) + "/" + encodeURIComponent(oid) + "/history";
export const ledgerDialoguePath = (kind: string, oid: string) =>
  "/api/ledger/" + encodeURIComponent(kind) + "/" + encodeURIComponent(oid) + "/dialogue";
export const exportPath = (kind: string, oid: string, revision?: number) => {
  const qs = new URLSearchParams();
  if (revision !== undefined) qs.set("revision", String(revision));
  return orderPath(kind, oid) + "/export?" + qs.toString();
};

export async function designSession(
  tid?: string,
  version?: number,
  friction = false,
  sourceSessionId?: string,
  opts?: { title?: string; brief?: string; domain?: string },
) {
  const s = await post<{ template_id: string; session_id: string }>("/api/builder/studio", {
    template_id: tid,
    from_version: version,
    friction,
    source_session_id: sourceSessionId,
    ...(opts?.title ? { title: opts.title } : {}),
    ...(opts?.brief ? { brief: opts.brief } : {}),
    ...(opts?.domain ? { domain: opts.domain } : {}),
  });
  return "/admin/templates/" + s.template_id + "/studio/" + s.session_id;
}

const FALLBACK_FIELD_LABELS_ZH: Record<string, string> = {
  entity: "核算主体",
  period: "会计期间",
  period_status: "账期状态",
  summary: "摘要说明",
  status: "状态",
  comment: "说明",
  amount: "金额",
  counterparty: "合作方",
  approval_status: "审批状态",
  currency: "币种",
  note: "备注",
  reason: "原因",
  subject: "主题",
  title: "标题",
  description: "描述",
  date: "日期",
};

const FALLBACK_FIELD_LABELS_EN: Record<string, string> = {
  entity: "Entity",
  period: "Period",
  period_status: "Period Status",
  summary: "Summary",
  status: "Status",
  comment: "Comment",
  amount: "Amount",
  counterparty: "Counterparty",
  approval_status: "Approval Status",
  currency: "Currency",
  note: "Note",
  reason: "Reason",
  subject: "Subject",
  title: "Title",
  description: "Description",
  date: "Date",
};

const FALLBACK_OPTION_LABELS_ZH: Record<string, string> = {
  closed: "已关账",
  open: "未关账",
  approved: "已签发",
  rejected: "已驳回",
  pending: "待处理",
  draft: "草稿",
  completed: "已完成",
  cancelled: "已取消",
};

const FALLBACK_OPTION_LABELS_EN: Record<string, string> = {
  closed: "Closed",
  open: "Open",
  approved: "Approved",
  rejected: "Rejected",
  pending: "Pending",
  draft: "Draft",
  completed: "Completed",
  cancelled: "Cancelled",
};

export function actionPreviewRows(
  prepared?: Record<string, any>,
  sources?: Record<string, ParameterSource>,
): ActionPreviewRow[] {
  const isEn = locale.value === "en";
  return buildActionPreviewRows(prepared, sources, {
    summary: t("work.preview.summary"),
    sourceProposal: t("work.compare.sourceProposal"),
    sourceProposalOverrodeScope: (orig) => t("work.compare.sourceProposalOverrodeScope", { orig }),
    sourceSlotFile: (filename) => t("work.compare.sourceSlotFile", { filename }),
    sourceSlotFileGeneric: t("work.compare.sourceSlotFileGeneric"),
    sourceSlotData: (step) => t("work.compare.sourceSlotData", { step }),
    sourceScope: t("work.compare.sourceScope"),
    sourceConst: t("work.compare.sourceConst"),
    sourceDefault: t("work.compare.sourceDefault"),
    sourceUnknown: t("work.compare.sourceUnknown"),
    fieldLabels: isEn ? FALLBACK_FIELD_LABELS_EN : FALLBACK_FIELD_LABELS_ZH,
    optionLabels: isEn ? FALLBACK_OPTION_LABELS_EN : FALLBACK_OPTION_LABELS_ZH,
  });
}
