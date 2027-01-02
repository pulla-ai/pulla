import { formatTime } from "../api";
import { t } from "../i18n";
import type { Lamp, OriginalReceipt } from "../workApi";

const HOLLOW_RECEIPT_RE = /^已采纳「[^」]+」回执$/;
const RISK_SUMMARY_RE = /HTTP\s*\d+|MCP|修改|替代|人工核实|来源不明|错误|失败|error|failed/i;

export function actorLabel(by?: string | null): string {
  if (!by) return t("work.system");
  if (by === "admin") return t("work.track.actorAdmin");
  return by;
}

export function isHollowReceiptSummary(s: Lamp, text: string): boolean {
  const clean = (text || "").trim();
  if (!clean) return true;
  if ((s.summary || "").trim()) return false;
  if (RISK_SUMMARY_RE.test(clean)) return false;
  return HOLLOW_RECEIPT_RE.test(clean);
}

export function isReceiptProtocolError(r: OriginalReceipt): boolean {
  return Boolean(
    r.protocol_error ||
      (r.http_status != null && (r.http_status < 200 || r.http_status >= 300)),
  );
}

export function stepAdoptedProtocolError(s: Lamp): boolean {
  return (s.receipts || []).some((r) => r.adopted && isReceiptProtocolError(r));
}

export function stepHasRisk(s: Lamp): boolean {
  return Boolean(
    s.is_fallback ||
      (s.kind !== "delivery" && s.provenance === "manual_verified") ||
      s.receipt_modified ||
      s.provenance === "modified_receipt" ||
      s.stale_receipt_adopted ||
      s.confirmation_mode === "full_auto" ||
      s.confirmation_mode === "step_authorized" ||
      (s.kind === "delivery" && s.evidence?.provisional === true) ||
      s.sub_order?.has_fallback ||
      stepAdoptedProtocolError(s),
  );
}

export function stepRiskBadges(s: Lamp): { key: string; label: string; tone: "warn" | "danger" }[] {
  const badges: { key: string; label: string; tone: "warn" | "danger" }[] = [];
  if (s.receipt_modified || s.provenance === "modified_receipt") {
    badges.push({ key: "modified", label: t("work.receipts.modified"), tone: "danger" });
  }
  if (stepAdoptedProtocolError(s)) {
    badges.push({ key: "protocol_error", label: t("work.track.riskProtocolError"), tone: "danger" });
  }
  if (s.is_fallback) {
    badges.push({ key: "fallback", label: t("work.track.riskFallback"), tone: "warn" });
  }
  if (s.kind !== "delivery" && s.provenance === "manual_verified") {
    badges.push({ key: "manual", label: t("work.track.riskManualVerified"), tone: "warn" });
  }
  if (s.stale_receipt_adopted) {
    badges.push({ key: "stale", label: t("work.receipts.reused"), tone: "warn" });
  }
  if (s.confirmation_mode === "full_auto") {
    badges.push({ key: "full_auto", label: t("work.track.riskFullAuto"), tone: "warn" });
  } else if (s.confirmation_mode === "step_authorized") {
    badges.push({ key: "step_auth", label: t("ledger.stepBadge.stepAuthTag"), tone: "warn" });
  }
  if (s.kind === "delivery" && s.evidence?.provisional === true) {
    badges.push({ key: "provisional", label: t("work.track.riskProvisional"), tone: "warn" });
  }
  if (s.sub_order?.has_fallback) {
    badges.push({ key: "sub_fallback", label: t("work.sub.fallback"), tone: "warn" });
  }
  return badges;
}

export function stepBusinessRef(s: Lamp): string {
  return (s.verification?.external_ref || "").trim();
}

export function isHistoricalReceipt(r: OriginalReceipt): boolean {
  return !r.adopted && Boolean(r.stale_upstream || r.newer_receipt_id);
}

export function stepHasActionExecution(s: Lamp): boolean {
  return Boolean(
    (s.write_count || 0) > 0 ||
      (s.receipts || []).some((r) => r.kind === "action" && !isHistoricalReceipt(r)) ||
      (s.executions || []).some((e) => e.kind === "action"),
  );
}

export function stepEndorsementStamp(s: Lamp): string {
  return s.executed_at || s.recorded_at || s.captured_at || s.sent_at || "";
}

export function stepEndorsementText(s: Lamp): string {
  let label: string;
  if (s.kind !== "delivery" && s.is_fallback) {
    label = t("work.track.endorseFallback");
  } else if (s.kind !== "delivery" && s.provenance === "manual_verified") {
    label = t("work.track.endorseManualVerified", {
      by: actorLabel(s.verification?.verified_by || s.confirmed_by),
    });
  } else if (s.kind === "action") {
    if (!stepHasActionExecution(s)) {
      label = t("work.track.endorseReadOnly");
    } else if (s.confirmation_mode === "full_auto") {
      label = t("work.track.endorseAutoWrite", { by: actorLabel(s.confirmed_by) });
    } else if (s.confirmation_mode === "step_authorized") {
      label = t("work.track.endorseStepAuthWrite", { by: actorLabel(s.confirmed_by) });
    } else if (s.confirmed_by) {
      label = t("work.track.endorseConfirmedWrite", { by: actorLabel(s.confirmed_by) });
    } else {
      label = t("work.track.endorseWriteRecorded");
    }
  } else if (s.kind === "capture") {
    label = t("work.track.endorseAutoCapture");
  } else if (s.confirmed_by) {
    label = t("work.track.endorseConfirmedDelivery", { by: actorLabel(s.confirmed_by) });
  } else {
    label = t("work.track.endorseArchivedDelivery");
  }
  const stamp = stepEndorsementStamp(s);
  return stamp ? `${label} · ${formatTime(stamp)}` : label;
}

export function stepConfirmLabel(s: Lamp): string {
  if (s.step_open) return t("work.track.openStep");
  if (s.kind !== "delivery" && s.provenance === "manual_verified") return t("work.track.provenanceManual");
  if (s.kind === "action" && !stepHasActionExecution(s) && !s.is_fallback && s.state === "done") {
    return t("ledger.stepBadge.readOnly");
  }
  const who = actorLabel(s.confirmed_by);
  if (s.confirmation_mode === "manual" && s.write_count) return t("ledger.stepBadge.manual", { by: who });
  if (s.confirmation_mode === "full_auto") return t("ledger.stepBadge.autoBy", { by: who });
  if (s.confirmation_mode === "step_authorized") return t("ledger.stepBadge.stepAuthBy", { by: who });
  return t("ledger.stepBadge.confirmedBy", { by: who });
}

type StepStatus = {
  label: string;
  state: string;
  waiting_confirm?: boolean;
  missing?: string | null;
};

export function localizeStepMissing(step: StepStatus, steps: StepStatus[] = []): string {
  if (step.state === "todo" && step.waiting_confirm) return t("work.track.missingWaitingConfirm");
  if (step.state === "grey") {
    const current = steps.find((item) => item.state === "todo");
    if (current) {
      const reason = t(current.waiting_confirm ? "work.track.missingWaitingConfirm" : "work.track.missingNotStarted");
      return t("work.track.missingFirstStep", { step: current.label, reason });
    }
  }
  return step.missing || "";
}

export function localizeOrderNext(order: {
  next?: string | null;
  waiting_confirm?: boolean;
  frozen?: { message?: string } | null;
  steps?: StepStatus[];
}): string {
  if (order.frozen) return order.frozen.message || order.next || "";
  const current = order.steps?.find((step) => step.state === "todo");
  return (current?.waiting_confirm ?? order.waiting_confirm)
    ? t("work.track.missingWaitingConfirm")
    : order.next || "";
}
