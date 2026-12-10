/** Mirrors the dict returned by pulla.work.view.view. */

export type StepState = "grey" | "todo" | "done" | "closed";
export type SlotKind = "delivery" | "capture" | "action";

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
  provenance?: "system_issued" | "manual_verified" | "self_reported" | null;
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
