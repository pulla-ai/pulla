import { t, type MessageKey } from "../i18n";

const HISTORY_ACTION_KEYS: Record<string, MessageKey> = {
  opened: "evidence.action.opened",
  renamed: "evidence.action.renamed",
  slot_changed: "evidence.action.slot_changed",
  user_confirmed: "evidence.action.user_confirmed",
  skipped: "evidence.action.skipped",
  redo: "evidence.action.redo",
  step_closed: "evidence.action.step_closed",
  step_restored: "evidence.action.step_restored",
  action_prepared: "evidence.action.action_prepared",
  sent: "evidence.action.sent",
  pending: "evidence.action.pending",
  executed: "evidence.action.executed",
  step_auto_revoked: "ledger.revokeStep",
  pending_resolved: "evidence.action.pending_resolved",
  reconciled_unresolved: "evidence.action.reconciled_unresolved",
  reviewer_assigned: "evidence.action.reviewer_assigned",
  transferred: "evidence.action.transferred",
  deleted: "evidence.action.deleted",
};

const ARCHIVED_COMPLETED_ACTIONS = new Set([
  "slot_changed",
  "user_confirmed",
  "executed",
  "pending_resolved",
]);

const ARCHIVED_WITH_STAGE_ACTIONS = new Set([
  ...ARCHIVED_COMPLETED_ACTIONS,
  "skipped",
  "step_closed",
]);

export function historyIncludesStage(event: Record<string, unknown>): boolean {
  const action = String(event.action || "");
  const stageId = String(event.stage || "");
  return event.goal_met === true && Boolean(stageId) && ARCHIVED_WITH_STAGE_ACTIONS.has(action);
}

export function historyActionLabel(event: Record<string, unknown>, stepLabels: Record<string, string> = {}): string {
  const action = String(event.action || "");
  const stageId = String(event.stage || "");
  const stepLabel = stageId ? (stepLabels[stageId] || stageId) : "";
  if (event.goal_met === true && stepLabel) {
    if (ARCHIVED_COMPLETED_ACTIONS.has(action)) {
      return t("work.track.historyCompletedArchived", { label: stepLabel });
    }
    if (action === "skipped") {
      const base = t("work.track.historySkippedArchived", { label: stepLabel });
      return event.reason ? `${base} · ${String(event.reason)}` : base;
    }
    if (action === "step_closed") {
      const base = t("work.track.historyClosedArchived", { label: stepLabel });
      return event.reason ? `${base} · ${String(event.reason)}` : base;
    }
  }
  const key = HISTORY_ACTION_KEYS[action];
  const base = key ? t(key) : action;
  const parts = [base];
  if (action === "reviewer_assigned") {
    parts.push(
      event.reviewer
        ? t("evidence.reviewerAssigned", { reviewer: String(event.reviewer) })
        : t("evidence.reviewerCleared"),
    );
  } else if (action === "transferred") {
    parts.push(
      t("evidence.transferred", {
        from: String(event.from || t("evidence.prevOwner")),
        to: String(event.to || t("evidence.newOwner")),
      }),
    );
  }
  if (action === "step_auto_revoked" && event.reason) {
    const reason = String(event.reason);
    parts.push(reason === "external_conflict" ? t("ledger.conflict") :
      reason === "action_pending" ? t("ledger.stepBadge.pending") :
      reason === "action_absent" || reason === "action_failed" ? t("ledger.writeFailed") : reason);
  } else if (event.reason) parts.push(String(event.reason));
  const cleared = Array.isArray(event.cleared) ? (event.cleared as string[]) : [];
  if (cleared.length) {
    parts.push(
      t("evidence.cascadeReset", {
        steps: cleared.map((id) => stepLabels[id] || id).join(t("work.listSep")),
      }),
    );
  }
  return parts.join(" · ");
}

// The history list describes business changes; technical events remain in snapshots.
export function isBusinessHistory(event: Record<string, unknown>): boolean {
  return ["opened", "renamed", "slot_changed", "user_confirmed", "executed", "step_auto_revoked", "redo", "skipped", "step_closed", "step_restored", "goal_changed", "pending_resolved", "reviewer_assigned", "transferred"].includes(String(event.action || ""));
}
