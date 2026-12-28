import type { PendingExternalState, TurnInterruptSummary, WorkSummary } from "../api";
import type { Lamp, Order } from "../workApi";
import type { t as translate } from "../i18n";

export function keepStepOpen(step: Lamp, preview?: Order["preview"]) {
  return (step.capabilities?.length || 0) > 1 || Boolean(preview?.keep_open);
}

export function externalStateBadge(t: typeof translate, pending?: PendingExternalState | null,
                                   work?: WorkSummary | null, stopped?: TurnInterruptSummary, started = stopped?.started_at) {
  if (stopped?.test_write_count !== undefined) {
    const parts = [t("chat.progress.testWrites", { count: stopped.test_write_count })];
    if (stopped.test_unconfirmed) parts.push(t("chat.progress.testUnknown", { count: stopped.test_unconfirmed }));
    if (!stopped.turn_test_attempts) parts.unshift(t("chat.progress.noNewTest"));
    return { cls: stopped.test_unconfirmed ? "pending" : "safe", text: parts.join(" · ") };
  }
  const count = work?.external_adopted_count ?? work?.external_write_count;
  const parts = count ? [t("chat.progress.extAdopted", { count })] : [];
  const received = work?.external_unadopted_count || 0;
  if (received) parts.push(t("chat.progress.extReceived", { count: received }));
  if (pending?.state === "sent_pending_reconcile" || pending?.state === "preview_not_sent") {
    const sent = pending.state === "sent_pending_reconcile";
    const step = pending.step_label || pending.step || t("chat.externalAction");
    const req = sent && pending.request_id ? " · " + pending.request_id.slice(0, 8) : "";
    parts.unshift(t(sent ? "chat.progress.extPending" : "chat.progress.extPreview", { step: step + req }));
    return { cls: sent ? "pending" : "preview", text: parts.join(" · ") };
  }
  if (received) return { cls: "pending", text: parts.join(" · ") };
  if (count && started && work?.last_external_write_at && Date.parse(work.last_external_write_at) < Date.parse(started))
    parts.unshift(t("chat.progress.noNewWrite"));
  if (count && work?.last_external_write) parts.push(t("chat.progress.extLatest", { name: work.last_external_write }));
  if (!count && (work?.external_attempted || work?.external_receipt_count))
    return { cls: "pending", text: t("chat.progress.extSent") };
  if (count === 0) parts.push(t("chat.progress.extNone"));
  return parts.length ? { cls: "safe", text: parts.join(" · ") } : null;
}
