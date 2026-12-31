/** Mirrors the dict returned by pulla.work.view.view. */

export type StepState = "grey" | "todo" | "done" | "closed" | "skipped";
export type OutcomeFlag = "unresolved" | "protocol_error" | "early_close" | "provisional" | "no_original" | "fallback" | "skipped";
export interface OrderOutcome {
  endpoint?: string;
  original_count: number;
  flags: OutcomeFlag[];
  child_flags: OutcomeFlag[];
}
export type SlotKind = "delivery" | "capture" | "action" | "sub_order";

export interface ParentChainNode {
  kind: string;
  order_id: string;
  subject: string;
  step: string;
  step_label: string;
}

export interface SubOrderStepState {
  outcome?: OrderOutcome;
  sub_kind: string;
  sub_title?: string;
  kind?: string;
  order_id?: string;
  subject?: string;
  mode?: "derived" | "attached";
  status?: string;
  progress?: { done: number; skipped?: number; total: number };
  current_step_label?: string;
  frozen?: boolean;
  truncated?: boolean;
  has_fallback?: boolean;
  revision?: number;
  latest_revision?: number;
  can_access?: boolean;
  can_spawn?: boolean;
  missing_opening_fields?: { name: string; label: string; type?: string; options?: string[]; required?: boolean }[];
}

export interface WorkFile {
  filename: string;
  sha256: string;
  type?: string;
}

export interface WorkStep {
  id: string;
  label: string;
  description: string;
  kind: SlotKind;
  provenance?: "system_issued" | "modified_receipt" | "manual_verified" | "self_reported" | "sub_order" | null;
  sub_order?: SubOrderStepState;
  is_fallback?: boolean;
  state: StepState;
  needs_confirm: boolean;
  is_action: boolean;
  missing: string | null;
  files: WorkFile[];
  evidence: Record<string, unknown>;
}

export interface FrozenAction {
  step: string;
  message: string;
}

export interface WorkView {
  outcome?: OrderOutcome;
  parent_chain?: ParentChainNode[];
  order_id: string;
  intent: string;
  revision: number;
  goal: string;
  kind: string;
  scope: Record<string, unknown>;
  steps: WorkStep[];
  closed_steps: WorkStep[];
  not_reached_steps: WorkStep[];
  next: string | null;
  goal_met: boolean;
  actions: Record<string, Record<string, unknown>>;
  frozen: FrozenAction | null;
  history_count: number;
  status: "pending" | "in_progress" | "goal_met";
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "system";
  text: string;
}
