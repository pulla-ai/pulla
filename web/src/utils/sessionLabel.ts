import type { ChatSessionSummary } from "../api";
import { t } from "../i18n";

export function sessionBusiness(item: ChatSessionSummary, includeSubject = true) {
  const work = item.work_brief;
  if (!work) return "";
  const status = work.status === "goal_met" ? t("ledger.statusFilter.goal_met")
    : work.status === "pending" ? t("ledger.statusFilter.pending") : t("ledger.statusFilter.in_progress");
  const label = includeSubject && (work.subject || work.intent);
  return [label, status, t("work.sessionLabel", { id: work.id.slice(0, 8) })].filter(Boolean).join(" · ");
}

export function sessionLabel(item: ChatSessionSummary) {
  return [item.title, sessionBusiness(item)].filter(Boolean).join(" · ");
}
