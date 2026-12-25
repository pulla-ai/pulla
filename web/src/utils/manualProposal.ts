import type { Parameter } from "../connectors";

export interface BoundPreviewItem {
  name: string;
  label: string;
  value: unknown;
  unresolved?: boolean;
  unit?: string;
}

export interface StepActionParams {
  proposal_schema?: Parameter[];
  proposal_keys?: string[];
  auto_bound?: string[];
  bound_preview?: BoundPreviewItem[];
}

export interface ProposalStepLike {
  id: string;
  action_params?: StepActionParams | null;
}

export function hasStructuredProposalSchema(step?: ProposalStepLike | null): boolean {
  return Array.isArray(step?.action_params?.proposal_schema);
}

export function initManualProposalDraft(
  step: ProposalStepLike,
  existing?: Record<string, any> | null,
): Record<string, any> {
  const fields = step.action_params?.proposal_schema || [];
  const next: Record<string, any> = existing ? { ...existing } : {};
  for (const field of fields) {
    if (!(field.name in next) && field.default !== undefined && field.default !== null) {
      next[field.name] = field.default;
    }
  }
  return next;
}

export function buildManualProposalPayload(
  step: ProposalStepLike,
  draftValues?: Record<string, any> | null,
  legacyText = "",
): { proposal: Record<string, unknown> } {
  if (hasStructuredProposalSchema(step)) {
    const fields = step.action_params?.proposal_schema || [];
    const proposal: Record<string, unknown> = {};
    const source = draftValues || {};
    for (const field of fields) {
      const value = source[field.name];
      if (value === undefined || value === null) continue;
      if (typeof value === "string" && !value.trim()) continue;
      if (typeof value === "number" && Number.isNaN(value)) continue;
      proposal[field.name] = value;
    }
    return { proposal };
  }
  const trimmed = legacyText.trim();
  if (!trimmed) return { proposal: {} };
  try {
    const parsed = JSON.parse(trimmed);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      return { proposal: parsed as Record<string, unknown> };
    }
  } catch {
    // Legacy non-schema custom handlers accept freeform comment text.
  }
  return { proposal: { comment: trimmed } };
}

export function retainManualProposalDrafts(
  drafts: Record<string, Record<string, any>>,
  steps: { id: string; state: string }[],
  sameOrder: boolean,
): Record<string, Record<string, any>> {
  if (!sameOrder) return {};
  const todoIds = new Set(steps.filter((s) => s.state === "todo").map((s) => s.id));
  const kept: Record<string, Record<string, any>> = {};
  for (const [sid, val] of Object.entries(drafts)) {
    if (todoIds.has(sid)) kept[sid] = val;
  }
  return kept;
}
