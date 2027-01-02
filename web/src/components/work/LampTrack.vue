<script setup lang="ts">
import ReceiptPanel from "./ReceiptPanel.vue";
import { keepStepOpen } from "../../utils/workStatus";
import { missingFiles, describeFiles } from "../../utils/fileContract";
import EvidenceTime from "./EvidenceTime.vue";
import { downloadFile } from "../../api";
import { computed, nextTick, onUnmounted, ref, watch } from "vue";
import { RouterLink } from "vue-router";
import { api, formatTime, formatTimeWithZone, request } from "../../api";
import { requestErrorMessage, t } from "../../i18n";
import {
  del,
  exportPath,
  orderPath,
  post,
  progressText,
  sharePath,
  focusSessionWork,
  type Artifact,
  type Lamp,
  type Order,
  type WorkCard,
} from "../../workApi";
import ActionComparison from "./ActionComparison.vue";
import ParameterInput from "../connectors/ParameterInput.vue";
import { historyActionLabel, historyIncludesStage, isBusinessHistory } from "../../utils/evidence";
import MarkdownText from "../MarkdownText.vue";
import ArchiveUpdates from "./ArchiveUpdates.vue";
import ConfirmButton from "../ConfirmButton.vue";
import NavIcon from "../NavIcon.vue";
import ArtifactPreview from "./ArtifactPreview.vue";
import WorkSubject from "./WorkSubject.vue";
import PriorExecutionNotice from "./PriorExecutionNotice.vue";
import SubOrderCard from "./SubOrderCard.vue";
import OutcomeNotes from "./OutcomeNotes.vue";
import StepVerificationCard from "./StepVerificationCard.vue";
import { delivered, hasProtocolError } from "../../utils/orderOutcome";
import {
  actorLabel,
  isHistoricalReceipt,
  isHollowReceiptSummary,
  stepAdoptedProtocolError,
  stepBusinessRef,
  stepConfirmLabel as formatStepConfirmLabel,
  stepEndorsementStamp,
  stepEndorsementText as formatStepEndorsementText,
  stepHasRisk,
  stepRiskBadges,
  localizeStepMissing,
  localizeOrderNext,
} from "../../utils/workStepDisplay";
import {
  buildManualProposalPayload,
  hasStructuredProposalSchema,
  initManualProposalDraft,
  retainManualProposalDrafts,
} from "../../utils/manualProposal";

const props = defineProps<{
  order: Order;
  card?: WorkCard | null;
  sid?: string;
  running?: boolean;
  waitingForUser?: boolean;
  trial?: string;
  modelConfigured?: boolean;
}>();
const emit = defineEmits<{ continueWork: [order: Order, step: string, text: string]; changed: [relay?: string, focused?: Order]; result: [value: Order]; deleted: [] }>();

const snapshot = ref<Order | null>(null);
const selected = ref("");
const summary = ref("");
const provisional = ref(false);
const provisionalNote = ref("");
const reason = ref("");
const files = ref<File[]>([]);
const deliveryError = ref("");
const modifiedWarning = ref(false);
const modificationNote = ref("");
watch([files, () => props.order.revision], () => {
  modifiedWarning.value = false;
  modificationNote.value = "";
}, { deep: true });
const outstanding = computed(() => missingFiles(current.value?.expected_files, files.value));

function revealDelivery() {
  nextTick(() => canvas.value?.querySelector(".delivery-submit")?.scrollIntoView({ block: "nearest" }));
}
function addFiles(event: Event) {
  const input = event.target as HTMLInputElement;
  const byName = new Map(files.value.map(f => [f.name, f]));
  for (const file of Array.from(input.files || [])) byName.set(file.name, file);
  files.value = [...byName.values()];
  input.value = "";
  deliveryError.value = "";
  revealDelivery();
}
const editActionOpen = ref(false);
const editPreviewToken = ref("");
const editJson = ref("");
const editedParameters = ref<Record<string, any>>({});
const editableFields = computed(() => {
  const p = displayOrder.value.preview?.prepared;
  return p?.parameters?.filter((f: { name: string }) => p.editable?.includes(f.name)) || [];
});
const manualOpen = ref<Record<string, boolean>>({});
const manualProposal = ref<Record<string, Record<string, Record<string, any>>>>({});
const selectedHandler = ref<Record<string, string>>({});
function activeCapability(s: Lamp, kind: "capture" | "action" | undefined = s.kind === "capture" ? "capture" : undefined) {
  const caps = (s.capabilities || []).filter((c) => !kind || c.kind === kind);
  if (!caps.length) return null;
  const picked = selectedHandler.value[s.id];
  return caps.find((c) => c.handler === picked) || (caps.length === 1 ? caps[0] : null);
}
function activeParamsFor(s: Lamp, kind?: "capture" | "action") {
  const cap = activeCapability(s, kind);
  return (s.capabilities?.length ? cap?.action_params : s.action_params) || null;
}
function selectCapability(s: Lamp, handler: string) {
  selectedHandler.value[s.id] = handler;
}
const rejectOpen = ref<Record<string, boolean>>({});
const relightOpen = ref<Record<string, boolean>>({});
const relightReason = ref("");
const skipOpen = ref<Record<string, boolean>>({});
const skipReason = ref("");
const resolveOpen = ref<Record<string, boolean>>({});
const resolveOutcome = ref<"confirmed_done" | "confirmed_not_applied">("confirmed_done");
const resolveNote = ref("");
const resolveTargetReq = ref("");
const goalMenuOpen = ref(false);
const canvas = ref<HTMLElement>();
const cascade = ref(-1);
const history = ref<Record<string, any>[] | null>(null);
const historyStep = ref("");
const moreHistory = ref(false);
const draft = ref<{ name: string; body: string; title: string; description?: string; warning?: string } | null>(null);
const notice = ref("");
const error = ref("");
const busy = ref(false);
const relightBanner = ref<{ prevRev: number; label: string; cleared: string[]; rev?: number } | null>(null);
const dismissedCascadeRev = ref<number | null>(null);
const lastSeenStates = ref<Record<string, string>>({});

const displayOrder = computed(() => snapshot.value || props.order);
const expandedNotes = ref<Record<string, boolean>>({});
const auditOpen = ref<Record<string, boolean>>({});
const reqOpen = ref<Record<string, boolean>>({});
watch(() => displayOrder.value.order_id, () => {
  expandedNotes.value = {};
  auditOpen.value = {};
  reqOpen.value = {};
});
function stepSummaryText(s: Lamp): string {
  return String(s.summary || s.receipt_summary || "").trim();
}
function isCleanDoneStep(s: Lamp): boolean {
  return lampState(s) === "done" && s.kind !== "sub_order";
}
function stepEndorsementText(s: Lamp): string {
  return formatStepEndorsementText(s);
}
function isLongStepNote(text: string): boolean {
  return text.length > 120 || text.split("\n").length > 3;
}
function hasPendingActionReceipt(s: Lamp): boolean {
  return (
    s.kind === "action" &&
    s.state === "todo" &&
    !displayOrder.value.frozen &&
    (s.receipts || []).some((r) => !r.adopted && !isHistoricalReceipt(r))
  );
}
function stepStateLabel(s: Lamp): string {
  if (hasPendingActionReceipt(s)) return t("work.track.state.pendingReview");
  return stateLabels.value[lampState(s)] || "";
}
const showGoalAdjustBtn = computed(() => {
  if (props.trial || isHistorical.value || displayOrder.value.frozen || displayOrder.value.can_write === false) return false;
  const hasRecoverable = Boolean(displayOrder.value.closed_steps?.length || displayOrder.value.not_reached_steps?.length);
  if (displayOrder.value.goal_met && !hasRecoverable) return false;
  return displayOrder.value.steps.length > 1 || hasRecoverable;
});
function baseArtifactName(f: Artifact): string {
  const raw = (f.original_filename || f.filename || "").trim();
  return raw.replace(/-\d+(?=\.[^.]+$|$)/, "");
}
function artifactSubBadge(s: Lamp, f: Artifact): string | undefined {
  const list = s.files || [];
  if (list.length < 2) return undefined;
  const key = baseArtifactName(f);
  const matches = list.filter((item) => baseArtifactName(item) === key);
  if (matches.length < 2) return undefined;
  const pos = matches.indexOf(f);
  if (pos === 0) return t("work.track.receiptFirst");
  if (pos > 0) return t("work.track.receiptFollowup");
  return undefined;
}
const copied = ref("");
let copiedTimer: ReturnType<typeof setTimeout> | undefined;
const handoff = computed(() => {
  const order = displayOrder.value;
  return [order.subject || order.intent, order.result_summary,
    order.external_unadopted_count ? t("work.stage.verify") : ""].filter(Boolean).join(" · ");
});
async function copyHandoff() {
  clearTimeout(copiedTimer);
  try {
    await navigator.clipboard.writeText(handoff.value);
    copied.value = t("work.stage.copied");
    copiedTimer = setTimeout(() => { copied.value = ""; }, 2200);
  } catch { copied.value = t("work.stage.copyManually"); }
}
watch(handoff, () => { clearTimeout(copiedTimer); copied.value = ""; });
onUnmounted(() => clearTimeout(copiedTimer));
const activeCascade = computed(() => {
  if (relightBanner.value) return relightBanner.value;
  const lc = displayOrder.value.last_cascade;
  if (!lc || dismissedCascadeRev.value === lc.revision) return null;
  return {
    prevRev: lc.prev_revision,
    label: lc.step_label || lc.step,
    cleared: lc.cleared.flatMap((id, index) => id === lc.step ? [] : [lc.cleared_labels?.[index] || id]),
    rev: lc.revision,
  };
});
const isHistorical = computed(() => Boolean(snapshot.value));
const readOnly = computed(() => isHistorical.value || (displayOrder.value.can_write === false && displayOrder.value.can_approve === false));
const current = computed(() => displayOrder.value.steps.find((s) => s.state === "todo"));
const activeLamp = computed(() => displayOrder.value.steps.find(s => ["waiting", "pending"].includes(lampState(s))) || current.value);
function jumpToCurrent() {
  const pod = canvas.value?.querySelector<HTMLElement>(".lamp-pod.is-current");
  if (!pod) return;
  pod.scrollIntoView({ block: "start" });
  pod.querySelector<HTMLButtonElement>(".pod-title")?.focus({ preventScroll: true });
}
const root = computed(() => orderPath(props.order.kind, props.order.order_id));
const litCount = computed(() => displayOrder.value.steps.filter((s) => s.state === "done").length);
const archivedOriginals = computed(() => {
  const raw: { key: string; filename: string; stepLabel: string; sha256: string }[] = [];
  const seen = new Set<string>();
  for (const s of displayOrder.value.steps || []) {
    for (const f of s.files || []) {
      if (f.generated_summary || !f.filename) continue;
      const sha = String(f.sha256 || "").trim();
      const dedupKey = sha ? `${sha}:${f.filename}` : `${s.id}:${f.filename}`;
      if (seen.has(dedupKey)) continue;
      seen.add(dedupKey);
      raw.push({
        key: `${s.id}:${sha || f.filename}:${raw.length}`,
        filename: f.filename,
        stepLabel: s.label || s.id,
        sha256: sha,
      });
    }
  }
  const nameCounts = new Map<string, number>();
  for (const item of raw) {
    nameCounts.set(item.filename, (nameCounts.get(item.filename) || 0) + 1);
  }
  return raw.map((item) => ({
    ...item,
    label: (nameCounts.get(item.filename) || 0) > 1
      ? `${item.filename} · ${item.stepLabel}`
      : item.filename,
  }));
});
const unresolvedReceipts = computed(() =>
  (displayOrder.value.unresolved_receipts || []).filter((u) => u.status === "unresolved"),
);
const adoptedProtocolErrors = computed(() =>
  (displayOrder.value.steps || []).some((s) => stepAdoptedProtocolError(s)),
);
const archivedProtocolError = computed(() =>
  Boolean(
    displayOrder.value.goal_met &&
      (hasProtocolError(displayOrder.value.outcome) || adoptedProtocolErrors.value),
  ),
);
const hasExternalException = computed(() =>
  Boolean(
    (displayOrder.value.external_unadopted_count || 0) > 0 ||
      displayOrder.value.frozen ||
      unresolvedReceipts.value.length > 0 ||
      adoptedProtocolErrors.value,
  ),
);
const stepLabelMap = computed(() => {
  const map: Record<string, string> = {};
  for (const s of [...props.order.steps, ...(props.order.closed_steps || []), ...(props.order.not_reached_steps || [])]) {
    map[s.id] = s.label;
  }
  return map;
});

watch(
  [() => props.order.order_id, () => props.order.revision],
  ([newId, newRev], prev) => {
    const [oldId, oldRev] = prev || [undefined, undefined];
    const prevSteps = oldId === newId ? lastSeenStates.value : {};
    const nextSteps: Record<string, string> = {};
    let firstDroppedIdx = -1;
    for (let idx = 0; idx < (props.order.steps || []).length; idx++) {
      const s = props.order.steps[idx];
      nextSteps[s.id] = s.state;
      if (
        oldId === newId &&
        oldRev !== newRev &&
        (prevSteps[s.id] === "done" || prevSteps[s.id] === "skipped") &&
        (s.state === "todo" || s.state === "grey") &&
        firstDroppedIdx < 0
      ) {
        firstDroppedIdx = Math.max(0, idx - 1);
      }
    }
    if (oldRev !== newRev) error.value = "";
    lastSeenStates.value = nextSteps;
    if (firstDroppedIdx >= 0) {
      cascade.value = firstDroppedIdx;
      setTimeout(() => {
        cascade.value = -1;
      }, 1200);
    }
    if (oldId !== newId) {
      relightBanner.value = null;
      dismissedCascadeRev.value = null;
      selectedHandler.value = {};
    }
    snapshot.value = null;
    selected.value = current.value?.id || props.order.steps.at(-1)?.id || "";
    summary.value = "";
    provisional.value = false;
    provisionalNote.value = "";
    reason.value = "";
    relightReason.value = "";
    skipOpen.value = {};
    skipReason.value = "";
    files.value = [];
    deliveryError.value = "";
    editActionOpen.value = false;
    editJson.value = "";
    manualOpen.value = {};
    manualProposal.value = retainManualProposalDrafts(
      manualProposal.value,
      props.order.steps || [],
      oldId === newId,
    );
    rejectOpen.value = {};
    relightOpen.value = {};
    resolveOpen.value = {};
    resolveNote.value = "";
    resolveTargetReq.value = "";
    goalMenuOpen.value = false;
  },
  { immediate: true },
);

function downstreamLabels(stepId: string): string[] {
  const idx = displayOrder.value.steps.findIndex((s) => s.id === stepId);
  if (idx < 0) return [];
  return displayOrder.value.steps
    .slice(idx + 1)
    .filter((s) => ["done", "skipped"].includes(s.state) || s.waiting_confirm)
    .map((s) => s.label);
}

function downstreamExecutedActions(stepId: string): string[] {
  const idx = displayOrder.value.steps.findIndex((s) => s.id === stepId);
  if (idx < 0) return [];
  return displayOrder.value.steps
    .slice(idx + 1)
    .filter((s) => s.locks_upstream || s.state === "pending" || displayOrder.value.frozen?.step === s.id)
    .map((s) => s.label);
}

function openActionEdit() {
  editPreviewToken.value = displayOrder.value.preview?.token || "";
  const prepared = (displayOrder.value.preview?.prepared || {}) as Record<string, any>;
  const values = prepared.proposal ?? prepared.after ?? prepared.change ?? {};
  editedParameters.value = Object.fromEntries(editableFields.value.map((f: {name:string}) => [f.name, values[f.name]]));
  editJson.value = JSON.stringify(values, null, 2);
  editActionOpen.value = !editActionOpen.value;
}

function writeLabels(s: Lamp) {
  return (s.capabilities || []).filter(c => c.kind === "action")
    .map(c => [c.connector_name, c.title || c.handler].filter(Boolean).join(" · ")).join(t("chat.listSeparator"));
}
function stepConfirmLabel(s: Lamp): string {
  return formatStepConfirmLabel(s);
}

function relayTextFor(op: string, s: Lamp, body: Record<string, unknown>): string | undefined {
  const r = String(body.reason || "").trim();
  if (op === "capture") return t("work.track.relayCapture", { label: s.label });
  if (op === "confirm") return t("work.track.relayConfirm", { label: s.label });
  if (op === "submit") {
    if (body.auto_step) return t("work.track.relayAutoStep", { label: s.label });
    return body.keep_open ? t("work.track.relaySubmitKeepOpen", {
      cap: displayOrder.value.preview?.capability_title || displayOrder.value.preview?.handler || s.label,
    }) : t("work.track.relaySubmit", { label: s.label });
  }
  if (op === "complete") return t("work.track.relayComplete", { label: s.label });
  if (op === "skip") return t("work.track.relaySkip", { label: s.label });
  if (op === "redo") {
    const target = s.kind === "action" ? t("work.track.relayTargetPreview") : t("work.track.relayTargetFiles");
    return r
      ? t("work.track.relayRedoWithReason", { label: s.label, reason: r })
      : t("work.track.relayRedo", { label: s.label, target });
  }
  if (op === "reconcile") return t("work.track.relayReconcile", { label: s.label });
  if (op === "resolve-pending") return t("work.track.relayResolvePending", { label: s.label });
  if (op === "close") return t("work.track.relayClose", { label: s.label });
  if (op === "restore") return t("work.track.relayRestore", { label: s.label });
  return undefined;
}

function relayModelNoteFor(op: string, s: Lamp, body: Record<string, unknown>): string | undefined {
  if (op === "submit") {
    if (body.auto_step) return t("work.track.relayAutoStepModelNote");
    return body.keep_open
      ? t("work.track.relaySubmitKeepOpenModelNote")
      : t("work.track.relaySubmitModelNote");
  }
  if (op === "capture") {
    return t("work.track.relayCaptureModelNote", { label: s.label });
  }
  return undefined;
}

const stateLabels = computed<Record<string, string>>(() => ({
  grey: t("work.track.state.grey"),
  todo: t("work.track.state.todo"),
  waiting: t("work.track.state.waiting"),
  pending: t("work.track.state.pending"),
  done: t("work.track.state.done"),
  skipped: t("work.track.state.skipped"),
}));

const kindLabels = computed<Record<string, string>>(() => ({
  delivery: t("work.track.kind.delivery"),
  capture: t("work.track.kind.capture"),
  action: t("work.track.kind.action"),
  sub_order: t("work.sub.kind"),
}));

function lampState(s: Lamp): string {
  if (displayOrder.value.frozen?.step === s.id) return "pending";
  if (!isHistorical.value && (displayOrder.value.preview?.step === s.id || s.waiting_confirm)) return "waiting";
  return s.state || "grey";
}

function pretty(value: unknown) {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

async function perform(
  op: string,
  s: Lamp,
  payload: Record<string, unknown> = {},
  opts?: { silent?: boolean },
) {
  if (busy.value || isHistorical.value) return;
  busy.value = true;
  error.value = "";
  notice.value = "";
  if (op === "redo") {
    cascade.value = props.order.steps.findIndex((item) => item.id === s.id);
    setTimeout(() => {
      cascade.value = -1;
    }, 900);
  }
  try {
    if (props.trial) {
      const attachments = op === "deliver" || op === "complete" ? await Promise.all(
        files.value.map(file => new Promise<{ filename: string; content_base64: string }>((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve({ filename: file.name, content_base64: String(reader.result).split(",")[1] });
          reader.onerror = () => reject(reader.error);
          reader.readAsDataURL(file);
        }))) : [];
      const value = await post<Order>(props.trial, {
        files: attachments,
        op,
        order_id: props.order.order_id,
        step: s.id,
        revision: props.order.revision,
        ...payload,
      });
      emit("result", value);
    } else {
      const body: Record<string, unknown> = {
        session_id: props.sid,
        step: s.id,
        revision: props.order.revision,
        reason: reason.value,
        ...payload,
      };
      if (op === "deliver" || (op === "complete" && files.value.length)) {
        deliveryError.value = "";
        if (!files.value.length || (!s.receipts?.length && outstanding.value.length)) return;
        const attached: Artifact[] = [];
        for (const file of files.value) {
          const res = await request<{ sha256: string }>(root.value + "/artifacts", {
            method: "POST",
            body: file,
            headers: { "Content-Type": "application/octet-stream" },
          });
          attached.push({ filename: file.name, sha256: res.sha256, type: file.type });
        }
        Object.assign(body, { files: attached });
      }
      const prevRev = props.order.revision;
      const clearedBefore = op === "redo" || op === "deliver" ? downstreamLabels(s.id) : [];
      const path =
        op === "confirm"
          ? "/confirm"
          : ["prepare", "reconcile", "submit", "resolve-pending", "revoke_auto"].includes(op)
            ? "/actions/" + s.id + "/" + op
            : "/steps/" + s.id + "/" + op;
      const canRelay = props.modelConfigured !== false;
      if (!opts?.silent && props.sid && canRelay) {
        body.relay = relayTextFor(op, s, body);
        const modelNote = relayModelNoteFor(op, s, body);
        if (modelNote) body.model_note = modelNote;
      }
      const res = await post<Record<string, any>>(root.value + path, body);
      if (op === "capture" && res.read_results) {
        error.value = res.read_results.filter((r: { error?: string }) => r.error)
          .map((r: { handler: string; error: string }) => r.handler + " · " + r.error).join(" / ");
      }
      if (op === "revoke_auto") {
        notice.value = t("work.track.stepAutoRevokedNotice", { label: s.label });
      }
      if (op === "reconcile") {
        const checked = res.unresolved_receipts?.find((u: {request:string}) => u.request === payload.request_id);
        notice.value = (checked?.status === "unresolved" || res.frozen)
          ? t("work.track.reconcileStillPending")
          : t("work.track.reconcileDone");
      }
      relightOpen.value = {};
      relightReason.value = "";
      resolveOpen.value = {};
      resolveNote.value = "";
      resolveTargetReq.value = "";
      goalMenuOpen.value = false;
      if (op === "prepare" || op === "submit" || op === "capture") {
        delete manualProposal.value[s.id];
        manualOpen.value[s.id] = false;
      }
      const clearedFromServer = Array.isArray(res?.cleared)
        ? (res.cleared as string[]).filter(id => id !== s.id).map((id) => stepLabelMap.value[id] || id)
        : [];
      const finalCleared = clearedFromServer.length ? clearedFromServer : clearedBefore;
      if (op === "redo" || (op === "deliver" && finalCleared.length)) {
        relightBanner.value = { prevRev, label: s.label, cleared: finalCleared };
      } else {
        relightBanner.value = null;
      }
      emit("changed", undefined, res as Order);
    }
  } catch (e) {
    const status = (e as { status?: number }).status;
    const msg = e instanceof Error ? e.message : t("work.operationFailed");
    if ((op === "deliver" || op === "complete") && (e as { code?: string }).code === "receipt_modified_confirm_required") {
      modifiedWarning.value = true;
      return;
    }
    if (op === "deliver" && !props.trial && status !== 409) {
      deliveryError.value = msg;
      return;
    }
    if (status === 409) {
      notice.value = t("work.track.conflictNotice", { msg });
    } else {
      error.value = msg;
    }
    emit("changed");
  } finally {
    busy.value = false;
  }
}

async function confirmRelight(s: Lamp, silent = false) {
  await perform("redo", s, { reason: relightReason.value.trim() }, { silent });
}

async function submitResolvePending(s: Lamp, reqId = "") {
  const noteText = resolveNote.value.trim();
  if (!noteText) {
    error.value = t("work.track.resolveNoteRequired");
    return;
  }
  const boundReq = reqId || (displayOrder.value.frozen?.step === s.id ? displayOrder.value.frozen?.request || "" : "");
  await perform("resolve-pending", s, {
    outcome: resolveOutcome.value,
    note: noteText,
    revision: displayOrder.value.revision,
    ...(boundReq ? { request_id: boundReq } : {}),
  });
}

function stubLamp(stepId: string): Lamp {
  const found =
    displayOrder.value.steps.find((s) => s.id === stepId) ||
    displayOrder.value.closed_steps?.find((s) => s.id === stepId) ||
    displayOrder.value.not_reached_steps?.find((s) => s.id === stepId);
  if (found) return found;
  return {
    id: stepId,
    label: stepLabelMap.value[stepId] || stepId,
    description: "",
    state: "closed",
    kind: "action",
    optional: false,
    stoppable: false,
    waiting_confirm: false,
    needs_confirm: true,
    missing: "",
    evidence: {},
    files: [],
  };
}

function openUnresolvedManual(u: { step: string; request: string }) {
  resolveTargetReq.value = resolveTargetReq.value === u.request ? "" : u.request;
  resolveOutcome.value = "confirmed_done";
  resolveNote.value = "";
}

async function deleteOrder() {
  if (busy.value || props.trial || isHistorical.value) return;
  busy.value = true;
  error.value = "";
  try {
    await del(root.value);
    emit("deleted");
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    busy.value = false;
  }
}

async function openSnapshot(rev: number) {
  if (rev === props.order.revision) {
    snapshot.value = null;
    history.value = null;
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const view = await request<Order>(`${root.value}?revision=${rev}`);
    snapshot.value = view;
    history.value = null;
    selected.value = view.steps.find((s) => s.state === "todo")?.id || view.steps.at(-1)?.id || "";
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    busy.value = false;
  }
}

async function declineSkip() {
  try {
    await post("/api/work/open/cancel", { session_id: props.sid, revision: props.card?.revision });
    emit("changed", t("work.track.relayContinueStep"));
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  }
}

async function loadHistory(step = "", more = false) {
  try {
    if (!more && history.value && historyStep.value === step) {
      history.value = null;
      return;
    }
    historyStep.value = step;
    const query = new URLSearchParams({ step, limit: "30" });
    if (more && history.value?.length) query.set("before", String(history.value.at(-1)?.revision));
    const { events } = await request<{ events: Record<string, any>[] }>(root.value + "/history?" + query);
    moreHistory.value = events.length === 30;
    history.value = more ? [...(history.value || []), ...events] : events;
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  }
}

const distilling = ref(false);
const draftSaving = ref(false);
const draftError = ref("");

async function distill() {
  if (distilling.value) return;
  distilling.value = true;
  try {
    error.value = "";
    draftError.value = "";
    draft.value = await post(root.value + "/distill-skill");
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    distilling.value = false;
  }
}

async function saveSkill() {
  if (!draft.value || draftSaving.value) return;
  const cleanName = String(draft.value.name || "").trim();
  const cleanBody = String(draft.value.body || "").trim();
  if (!cleanName || !cleanBody) {
    draftError.value = t("work.track.skillFieldsRequired");
    return;
  }
  draftSaving.value = true;
  draftError.value = "";
  try {
    const saved = await api.createSkill({
      name: cleanName,
      title: String(draft.value.title || "").trim(),
      description: String(draft.value.description || "").trim(),
      body: cleanBody,
    });
    notice.value = t("work.track.skillSaved", { title: saved.title || saved.name, name: saved.name });
    draft.value = null;
  } catch (e) {
    draftError.value = requestErrorMessage(e, t("work.operationFailed"));
  } finally {
    draftSaving.value = false;
  }
}

function closeFrom(s: Lamp) {
  void perform("close", s);
}

function askAssistantContinue(s: Lamp) {
  if (props.running || busy.value || props.trial || readOnly.value || !props.sid) return;
  emit(
    "continueWork", displayOrder.value, s.id,
    t("work.track.relayContinueCurrent", {
      subject: displayOrder.value.subject || displayOrder.value.intent || displayOrder.value.title,
      label: s.label,
    }),
  );
}

function ensureManualProposal(s: Lamp): Record<string, any> {
  const handler = activeCapability(s)?.handler || "";
  manualProposal.value[s.id] ||= {};
  const drafts = manualProposal.value[s.id];
  if (!drafts[handler]) drafts[handler] = initManualProposalDraft({ id: s.id, action_params: activeParamsFor(s) });
  return drafts[handler];
}

function toggleManualPreview(s: Lamp) {
  const next = !manualOpen.value[s.id];
  manualOpen.value[s.id] = next;
  if (next) ensureManualProposal(s);
}

function proposalFor(s: Lamp) {
  const draft = ensureManualProposal(s);
  return buildManualProposalPayload({ id: s.id, action_params: activeParamsFor(s) }, draft, draft.jsonText);
}

function submitProposal(s: Lamp, op: "capture" | "prepare" | "submit", keepOpen?: boolean) {
  try {
    if (op === "submit") {
      const preview = displayOrder.value.preview;
      const proposal = preview?.prepared?.parameters ? editedParameters.value
        : buildManualProposalPayload({ id: s.id }, null, editJson.value).proposal;
      return perform(op, s, { proposal, token: editPreviewToken.value, keep_open: keepStepOpen(s, preview) });
    }
    const handler = activeCapability(s)?.handler;
    return perform(op, s, { ...proposalFor(s), ...(handler ? { handler } : {}), keep_open: keepOpen });
  } catch {
    error.value = t("work.track.invalidProposal");
  }
}

async function focusParent(kind: string, oid: string) {
  if (!props.sid || busy.value) return;
  busy.value = true; error.value = "";
  try { await focusSessionWork(props.sid, kind, oid); emit("changed"); }
  catch (e) { error.value = e instanceof Error ? e.message : String(e); }
  finally { busy.value = false; }
}
</script>

<template>
  <section class="run-stage">
    <div class="run-summary">
    <nav v-if="displayOrder.parent_chain?.length" class="sub-breadcrumb" :aria-label="t('work.sub.path')">
      <template v-for="parent in displayOrder.parent_chain" :key="parent.order_id">
        <button v-if="sid && !isHistorical" type="button" class="link-btn" :disabled="busy" @click="focusParent(parent.kind, parent.order_id)">{{ parent.subject }}</button>
        <RouterLink v-else :to="{ path: '/ledger', query: { kind: parent.kind, order: parent.order_id } }">{{ parent.subject }}</RouterLink><span aria-hidden="true">›</span>
      </template>
      <span aria-current="page">{{ displayOrder.subject || displayOrder.intent }}</span>
    </nav>
    <WorkSubject v-if="!trial" class="run-subject" :key="displayOrder.order_id" compact :order="displayOrder" :editable="!isHistorical && displayOrder.can_write !== false"
      @renamed="emit('result', $event); emit('changed')" />
    <div v-if="isHistorical" class="run-banner historical" role="status">
      <strong>{{ t("work.track.historicalTitle", { rev: displayOrder.revision }) }}</strong>
      <span>{{ t("work.track.historicalHint", { rev: props.order.revision }) }}</span>
      <button class="btn ghost compact" style="margin-left: auto" type="button" @click="snapshot = null">
        {{ t("work.track.backToCurrent") }}
      </button>
    </div>
    <div v-else-if="displayOrder.role === 'viewer'" class="run-banner historical" role="status">
      <strong>{{ t("work.track.viewerTitle") }}</strong>
      <span>{{ t("work.track.viewerDesc", { owner: displayOrder.owner ? actorLabel(displayOrder.owner) : t("work.track.colleagueFallback") }) }}</span>
      <button
        v-if="displayOrder.result_summary"
        type="button"
        class="btn-copy-handoff"
        style="margin-left: auto"
        @click="copyHandoff"
      >
        <NavIcon name="copy" :size="12" />
        <span>{{ copied || t("work.stage.copy") }}</span>
      </button>
    </div>
    <div
      v-else
      class="run-banner"
      :class="{ frozen: displayOrder.frozen, warn: archivedProtocolError, done: displayOrder.goal_met && delivered(displayOrder.outcome) }"
      role="status"
    >
      <strong>
        <span v-if="displayOrder.goal_met && delivered(displayOrder.outcome)" aria-hidden="true">✓ </span>{{ displayOrder.frozen ? t("work.track.bannerFrozen") : displayOrder.goal_met
          ? t(archivedProtocolError ? "work.track.bannerArchivedProtocolError" : delivered(displayOrder.outcome) ? "work.track.bannerDone" : "work.outcome.archived") : waitingForUser || (activeLamp && lampState(activeLamp) === "waiting")
          ? t("work.needsDecision") : activeLamp && hasPendingActionReceipt(activeLamp)
          ? t("work.track.state.pendingReview") : running ? t("work.working") : activeLamp?.kind === "delivery"
          ? t("work.needsFiles") : t("work.needsInput") }}
      </strong>
      <span v-if="displayOrder.frozen">{{ displayOrder.frozen.message }}</span>
      <details v-else-if="displayOrder.goal_met && archivedOriginals.length" class="run-archive" :key="displayOrder.order_id">
        <summary>{{ t("work.track.archivedOriginalsLabel") }} · {{ archivedOriginals.length }}</summary>
        <div class="archive-chips">
          <span v-for="item in archivedOriginals" :key="item.key" class="archive-chip">{{ item.label }}</span>
        </div>
      </details>
      <button v-else-if="!displayOrder.goal_met && activeLamp" class="jump-current" type="button"
        :title="t('work.track.jumpCurrent')" @click="jumpToCurrent">
        <span>{{ activeLamp.label }}</span><span aria-hidden="true">↓</span>
      </button>
      <span v-else-if="!displayOrder.goal_met">{{ localizeOrderNext(displayOrder) || t("work.track.defaultNext") }}</span>
      <div v-if="displayOrder.result_summary || showGoalAdjustBtn" class="run-banner-actions">
        <button
          v-if="displayOrder.result_summary"
          type="button"
          class="btn-copy-handoff"
          @click="copyHandoff"
        >
          <NavIcon name="copy" :size="12" />
          <span>{{ copied || t("work.stage.copy") }}</span>
        </button>
        <button
          v-if="showGoalAdjustBtn"
          type="button"
          class="btn ghost compact"
          :aria-expanded="goalMenuOpen"
          @click="goalMenuOpen = !goalMenuOpen"
        >
          {{ goalMenuOpen ? t("work.track.hideGoalAdjust") : t("work.track.adjustGoal") }}
        </button>
      </div>
    </div>

    <p v-if="displayOrder.result_summary" class="run-conclusion" :title="displayOrder.result_summary">
      <strong v-if="displayOrder.result_conclusion">{{ t("work.track.conclusionLabel") }} · </strong>
      {{ displayOrder.result_conclusion || displayOrder.result_summary }}
      <small v-if="displayOrder.result_conclusion && displayOrder.transport_summary">{{ displayOrder.transport_summary }}</small>
    </p>

    <div
      v-if="hasExternalException && ((displayOrder.external_unadopted_count || 0) > 0 || (displayOrder.external_attempt_count || 0) > 0 || adoptedProtocolErrors)"
      class="external-exception-bar"
      role="status"
    >
      <div class="external-exception-head">
        <span class="external-exception-title">
          <NavIcon name="alert" :size="13" />
          <strong>{{ displayOrder.external_unadopted_count ? t("work.stage.verify") : t("work.track.externalExceptionTitle") }}</strong>
        </span>
        <span v-if="displayOrder.external_unadopted_count" class="external-exception-pill">
          {{ t("work.track.externalPendingCount", { count: displayOrder.external_unadopted_count }) }}
        </span>
      </div>
      <small v-if="displayOrder.external_attempt_count" class="external-exception-counts">
        {{ t("work.stage.counts", {
          sent: displayOrder.external_attempt_count,
          received: displayOrder.external_receipt_count || 0,
          used: displayOrder.external_adopted_count || 0,
        }) }}
      </small>
    </div>

    <OutcomeNotes :outcome="displayOrder.outcome" />
    <ArchiveUpdates v-if="displayOrder.post_archive_updates && !isHistorical" :order="displayOrder" :key="displayOrder.order_id + displayOrder.post_archive_updates.latest_at" />
    <div v-if="goalMenuOpen && !trial && !readOnly" class="goal-adjust-bar">
      <p class="muted" style="margin: 0 0 6px; font-size: 12px">
        {{ t("work.track.goalAdjustDesc") }}
      </p>
      <div class="trial-btns" style="flex-wrap: wrap">
        <template v-for="(s, idx) in displayOrder.steps" :key="'cut-' + s.id">
          <ConfirmButton
            v-if="idx > 0 && s.state !== 'done' && s.state !== 'skipped'"
            :label="t('work.track.cutAfter', { label: displayOrder.steps[idx - 1].label })"
            btn-class="btn ghost compact"
            :confirm-text="t('work.track.confirmCut')"
            :message="t('work.track.cutMessage', { step: s.label, prev: displayOrder.steps[idx - 1].label })"
            @confirm="closeFrom(s)"
          />
        </template>
        <button
          v-for="s in [...(displayOrder.closed_steps || []), ...(displayOrder.not_reached_steps || [])]"
          :key="'res-' + s.id"
          type="button"
          class="btn soft compact"
          :disabled="busy"
          @click="perform('restore', s)"
        >
          {{ t("work.track.restoreStep", { label: s.label }) }}
        </button>
      </div>
    </div>

    <ReceiptPanel v-for="s in displayOrder.closed_steps" :key="s.id" :step="s" :root="trial ? undefined : root"
      :revision="isHistorical ? displayOrder.revision : undefined" />
    <div v-for="u in (displayOrder.unresolved_receipts || []).filter(u => !u.receipt_id && u.files?.length)" :key="u.request" class="unresolved-strip"><strong>{{ t("work.track.reconciledReceipt", { step: stepLabelMap[u.step] || u.step }) }}</strong><EvidenceTime :item="u" /><ArtifactPreview v-for="f in u.files" :key="f.filename + f.sha256" :file="f" :root="root" /></div>
    <div v-if="!trial && !isHistorical && unresolvedReceipts.length" class="unresolved-strip" role="alert">
      <strong>{{ t("work.track.unresolvedHeading", { count: unresolvedReceipts.length }) }}</strong>
      <div v-for="u in unresolvedReceipts" :key="u.request" class="unresolved-row">
        <span>
          {{ t("work.track.unresolvedItem", { step: stepLabelMap[u.step] || u.step }) }} <code>{{ u.request }}</code>
          <template v-if="u.sent_at">{{ t("work.track.unresolvedSentAt", { time: formatTime(u.sent_at) }) }}</template>{{ t("work.track.unresolvedTail") }}
        </span>
        <div v-if="!readOnly" class="trial-btns" style="margin-top: 4px">
          <button
            type="button"
            class="btn soft compact"
            :disabled="busy"
            @click="perform('reconcile', stubLamp(u.step), { request_id: u.request })"
          >
            {{ t("work.track.reconcileBtn") }}
          </button>
          <button type="button" class="btn ghost compact" :disabled="busy" @click="openUnresolvedManual(u)">
            {{ resolveTargetReq === u.request ? t("work.track.hideManualResolve") : t("work.track.openManualResolve") }}
          </button>
        </div>
        <div v-if="resolveTargetReq === u.request" class="manual-box" style="margin-top: 6px">
          <label class="field">
            {{ t("work.track.resolveOutcomeLabel") }}
            <select v-model="resolveOutcome">
              <option value="confirmed_done">{{ t("work.track.resolveDoneOpt") }}</option>
              <option value="confirmed_not_applied">{{ t("work.track.resolveNotAppliedOpt") }}</option>
            </select>
          </label>
          <label class="field">
            {{ t("work.track.resolveNoteLabel") }}
            <input v-model="resolveNote" :placeholder="t('work.track.resolveNotePlaceholder')" />
          </label>
          <button
            type="button"
            class="btn primary sm"
            :disabled="busy || !resolveNote.trim()"
            @click="submitResolvePending(stubLamp(u.step), u.request)"
          >
            {{ t("work.track.submitResolve") }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="displayOrder.continues || displayOrder.continued_by?.length" class="lineage-bar">
      <RouterLink
        v-if="displayOrder.continues"
        class="lineage-chip"
        :to="{ path: '/ledger', query: { kind: displayOrder.continues.kind, order: displayOrder.continues.order_id } }"
      >
        {{ t("work.track.continuesFrom", { target: displayOrder.continues.subject || displayOrder.continues.intent || displayOrder.continues.order_id.slice(0, 8) }) }}
      </RouterLink>
      <RouterLink
        v-for="child in displayOrder.continued_by || []"
        :key="child.order_id"
        class="lineage-chip"
        :to="{ path: '/ledger', query: { kind: child.kind, order: child.order_id } }"
      >
        {{ t("work.track.continuedBy", { target: child.subject || child.intent || child.order_id.slice(0, 8) }) }}
      </RouterLink>
    </div>

    <p v-if="error" class="error run-alert" role="alert">{{ error }}</p>
    <p v-if="notice" class="notice-bar run-alert">{{ notice }}</p>
    <div v-if="activeCascade && !isHistorical && !trial" class="relight-timemachine-bar" role="status">
      <span>
        {{ t("work.track.cascadePrefix", { label: activeCascade.label }) }} <strong>r{{ activeCascade.prevRev }}</strong> {{ t("work.track.cascadeArchived") }}<template v-if="activeCascade.cleared.length">{{ t("work.track.cascadeCleared", { steps: activeCascade.cleared.join(t("work.listSep")) }) }}</template>
      </span>
      <div style="display: flex; gap: 6px; align-items: center">
        <button type="button" class="btn ghost compact" @click="openSnapshot(activeCascade.prevRev)">
          {{ t("work.track.viewOldVersion") }}
        </button>
        <button
          type="button"
          class="btn ghost icon-btn compact"
          :aria-label="t('work.track.dismissNotice')"
          @click="
            relightBanner = null;
            if (activeCascade.rev != null) dismissedCascadeRev = activeCascade.rev;
          "
        >
          <NavIcon name="close" :size="14" />
        </button>
      </div>
    </div>

    </div>

    <div class="run-body">
      <div ref="canvas" class="lamp-canvas mode-trial run-canvas">
        <div class="lamp-column">
          <template v-for="(s, i) in displayOrder.steps" :key="s.id">
            <div
              v-if="i"
              class="connector"
              :class="{
                lit: ['done', 'skipped'].includes(lampState(displayOrder.steps[i - 1])),
                charging:
                  !isHistorical &&
                  ['done', 'skipped'].includes(lampState(displayOrder.steps[i - 1])) &&
                  ['todo', 'waiting'].includes(lampState(s)),
              }"
            />
            <article
              class="lamp-pod"
              :class="[
                'st-' + lampState(s),
                {
                  'sealed-pod': ['capture', 'action'].includes(s.kind),
                  selected: selected === s.id,
                  'is-current': activeLamp?.id === s.id,
                  compacted: !trial && selected !== s.id && ['done', 'skipped'].includes(lampState(s)),
                  'done-compact': isCleanDoneStep(s) && selected !== s.id,
                  'done-expanded': isCleanDoneStep(s) && selected === s.id,
                  'has-risk': isCleanDoneStep(s) && stepHasRisk(s),
                  cascading: cascade >= 0 && i > cascade,
                },
              ]"
              :style="{ '--cascade-delay': cascade >= 0 && i > cascade ? (i - cascade) * 100 + 'ms' : '0ms' }"
              @click="selected = selected === s.id ? '' : s.id"
            >
              <div class="bulb-col">
                <span class="bulb" :class="'kind-' + (s.kind || 'delivery')">
                  {{ lampState(s) === "done" ? "✓" : lampState(s) === "skipped" ? "↷" : i + 1 }}
                </span>
              </div>

              <div class="pod-main">
                <!-- Clean 3-layer Done Step (Protagonist Originals + Quiet Endorsement + Unified Audit Drawer) -->
                <template v-if="isCleanDoneStep(s)">
                  <template v-if="selected !== s.id">
                    <div class="pod-top done-compact-row">
                      <div class="pod-title-group">
                        <button type="button" class="pod-title" :aria-pressed="false" @click.stop="selected = s.id">{{ s.label }}</button>
                        <span v-if="stepBusinessRef(s)" class="ref-pill">{{ stepBusinessRef(s) }}</span>
                      </div>
                      <span class="pod-collapsed-meta">
                        <span>{{ s.files?.length ? t("work.track.originalsCount", { count: s.files.length }) : t("work.track.state.done") }}</span>
                        <NavIcon name="chevron-right" :size="13" />
                      </span>
                    </div>
                    <div v-if="stepHasRisk(s)" class="risk-pills">
                      <span v-for="rb in stepRiskBadges(s)" :key="rb.key" class="risk-pill" :class="'tone-' + rb.tone">{{ rb.label }}</span>
                    </div>
                  </template>

                  <template v-else>
                    <!-- Layer 1: Step Header -->
                    <div class="pod-top done-expanded-head">
                      <div class="pod-title-col">
                        <button type="button" class="pod-title" :aria-pressed="true" @click.stop="selected = ''">{{ s.label }}</button>
                        <span v-if="stepBusinessRef(s)" class="ref-pill ref-pill-expanded">{{ t("work.track.receiptRefPrefix") }} {{ stepBusinessRef(s) }}</span>
                      </div>
                      <button type="button" class="pod-state-toggle" @click.stop="selected = ''">{{ t("work.track.state.done") }} ▴</button>
                    </div>

                    <!-- Layer 2: Risk Callouts (if any) -> Substantive Conclusion (if non-hollow) -> Deliverable Originals -->
                    <div class="done-clean-body" @click.stop>
                      <template v-if="stepHasRisk(s)">
                        <StepVerificationCard v-if="s.verification?.source === 'manual_verification'" :verification="s.verification" />
                        <div v-if="s.receipt_modified || s.provenance === 'modified_receipt'" class="done-risk-callout tone-danger" role="note">
                          <NavIcon name="alert" :size="13" />
                          <div>
                            <strong>{{ t("work.receipts.modified") }}</strong>
                            <div v-if="s.modification_note">{{ s.modification_note }}</div>
                          </div>
                        </div>
                        <div v-if="stepAdoptedProtocolError(s)" class="done-risk-callout tone-danger" role="note">
                          <NavIcon name="alert" :size="13" />
                          <div><strong>{{ t("work.track.riskProtocolError") }}</strong></div>
                        </div>
                        <div v-if="s.is_fallback" class="done-risk-callout tone-warn" role="note">
                          <NavIcon name="alert" :size="13" />
                          <div><strong>{{ t("work.track.provenanceFallback") }}</strong></div>
                        </div>
                        <div v-if="s.stale_receipt_adopted" class="done-risk-callout tone-warn" role="note">
                          <NavIcon name="alert" :size="13" />
                          <div>
                            <strong>{{ t("work.receipts.reused") }}</strong>
                            <div v-if="s.stale_receipt_note">{{ s.stale_receipt_note }}</div>
                          </div>
                        </div>
                        <div v-if="s.confirmation_mode === 'full_auto' || s.confirmation_mode === 'step_authorized'" class="done-risk-callout tone-warn" role="note">
                          <NavIcon name="zap" :size="13" />
                          <div><strong>{{ stepConfirmLabel(s) }}</strong></div>
                        </div>
                        <div v-if="s.kind === 'delivery' && s.evidence?.provisional === true" class="done-risk-callout tone-warn provisional-text" role="note">
                          <NavIcon name="alert" :size="13" />
                          <div>
                            <strong>{{ t("work.provisional") }}</strong><template v-if="s.evidence.provisional_note"> · {{ s.evidence.provisional_note }}</template>
                          </div>
                        </div>
                      </template>

                      <div v-if="stepSummaryText(s) && !isHollowReceiptSummary(s, stepSummaryText(s))" class="fact-md-wrap">
                        <div class="fact-md" :class="{ 'fact-md-clamped': isLongStepNote(stepSummaryText(s)) && !expandedNotes[s.id] }">
                          <MarkdownText :source="stepSummaryText(s)" />
                        </div>
                        <button v-if="isLongStepNote(stepSummaryText(s))" type="button" class="link-btn note-toggle" @click="expandedNotes[s.id] = !expandedNotes[s.id]">
                          {{ expandedNotes[s.id] ? t("work.track.collapseFullNote") : t("work.track.expandFullNote") }}
                        </button>
                      </div>

                      <div v-if="s.files?.length" class="done-files-list">
                        <ArtifactPreview
                          v-for="f in s.files"
                          :key="f.sha256 + f.filename"
                          :root="root"
                          :file="f"
                          :sub-badge="artifactSubBadge(s, f)"
                          :revision="isHistorical ? displayOrder.revision : undefined"
                        />
                      </div>

                      <!-- Layer 3: Quiet Single-Line Endorsement + Unified Audit Drawer -->
                      <div class="done-endorse-wrap">
                        <div class="done-endorse-bar">
                          <span
                            class="endorse-line"
                            :title="stepEndorsementStamp(s) ? formatTimeWithZone(stepEndorsementStamp(s)) : undefined"
                          >
                            <NavIcon name="shield" :size="13" class="endorse-icon" />
                            <span>{{ stepEndorsementText(s) }}</span>
                          </span>
                          <button
                            type="button"
                            class="audit-toggle"
                            :aria-expanded="Boolean(auditOpen[s.id])"
                            @click="auditOpen[s.id] = !auditOpen[s.id]"
                          >
                            <span>{{ s.receipts?.length || s.verification?.source === 'external_api' ? t("work.track.auditAndReceipts") : t("work.track.auditRecord") }}</span>
                            <NavIcon name="chevron-right" :size="13" class="audit-chevron" :class="{ open: auditOpen[s.id] }" />
                          </button>
                        </div>

                        <div v-if="auditOpen[s.id]" class="audit-drawer">
                          <div v-if="s.confirmed_by && !s.is_fallback" class="audit-meta-row">
                            <span class="audit-meta-label">{{ t("work.track.auditConfirmMode") }}</span>
                            <span>{{ stepConfirmLabel(s) }}</span>
                          </div>
                          <EvidenceTime :item="s" />
                          <StepVerificationCard v-if="s.verification?.source === 'external_api'" :verification="s.verification" />
                          <ReceiptPanel
                            v-if="s.receipts?.length"
                            :step="s"
                            :editable="false"
                            embedded
                            :root="trial ? undefined : root"
                            :revision="isHistorical ? displayOrder.revision : undefined"
                          />
                          <div v-if="!trial || s.description" class="audit-actions-row">
                            <template v-if="!trial && !isHistorical && !readOnly && displayOrder.can_approve !== false">
                              <button
                                v-if="!downstreamExecutedActions(s.id).length"
                                class="relight"
                                type="button"
                                :disabled="busy || !!displayOrder.frozen"
                                @click="
                                  relightOpen[s.id] = !relightOpen[s.id];
                                  relightReason = '';
                                "
                              >
                                <NavIcon v-if="!relightOpen[s.id]" name="refresh" :size="12" />{{ relightOpen[s.id] ? t("work.track.cancelRedo") : t("work.track.redoStep") }}
                              </button>
                              <span
                                v-else
                                class="relight-locked"
                                :title="t('work.track.redoLockedByAction', { actions: downstreamExecutedActions(s.id).join(t('work.listSep')) })"
                              >
                                <NavIcon name="lock" :size="11" />{{ t("work.track.redoLockedByAction", { actions: downstreamExecutedActions(s.id).join(t("work.listSep")) }) }}
                              </span>
                            </template>
                            <button v-if="!trial" class="link-btn" type="button" @click="loadHistory(s.id)">{{ t("work.track.stepHistory") }}</button>
                            <button
                              v-if="s.description"
                              class="link-btn"
                              type="button"
                              :aria-expanded="Boolean(reqOpen[s.id])"
                              @click="reqOpen[s.id] = !reqOpen[s.id]"
                            >
                              {{ reqOpen[s.id] ? t("work.track.hideStepRequirements") : t("work.track.viewStepRequirements") }}
                            </button>
                          </div>
                          <p v-if="reqOpen[s.id] && s.description" class="audit-req-box">{{ s.description }}</p>

                          <div v-if="!trial && !isHistorical && !readOnly && relightOpen[s.id] && !downstreamExecutedActions(s.id).length" class="manual-box">
                            <p class="relight-warn">
                              {{ t("work.track.redoWarnPrefix", { label: s.label }) }}<template v-if="downstreamLabels(s.id).length"
                                >{{ t("work.track.redoWarnDownstream") }}<strong>{{ downstreamLabels(s.id).join(t("work.listSep")) }}</strong></template
                              >{{ t("work.track.redoWarnSuffix") }}
                            </p>
                            <label class="field">
                              {{ t("work.track.redoReasonLabel") }}
                              <input v-model="relightReason" :placeholder="t('work.track.redoReasonPlaceholder')" />
                            </label>
                            <div class="trial-btns" style="flex-wrap: wrap">
                              <button class="btn danger sm" type="button" :disabled="busy" @click="confirmRelight(s, false)">
                                {{ t("work.track.returnAndRevise") }}
                              </button>
                              <button class="btn sm" type="button" :disabled="busy" @click="confirmRelight(s, true)">
                                {{ t("work.track.returnManual") }}
                              </button>
                              <button class="btn ghost sm" type="button" @click="relightOpen[s.id] = false">{{ t("work.cancel") }}</button>
                            </div>
                          </div>
                        </div>
                      </div>
                    </div>
                  </template>
                </template>

                <!-- Active / Pending / Waiting / Skipped / Grey / Sub-order Steps (preserved intact) -->
                <template v-else>
                <div class="pod-top">
                  <button type="button" class="pod-title" :aria-pressed="selected === s.id"
                    @click.stop="selected = selected === s.id ? '' : s.id">{{ s.label }}</button>
                  <span class="pod-state-label">{{ stepStateLabel(s) }}</span>
                </div>

                <details v-if="!trial && !s.skip_reason && s.description?.length > 90 && (!s.missing || s.missing === s.description)"
                  :key="displayOrder.order_id + s.id" class="pod-desc instructions" @click.stop>
                  <summary>{{ t("work.track.instructions") }}</summary>
                  {{ s.description }}
                </details>
                <p v-else class="pod-desc">{{ s.skip_reason || localizeStepMissing(s, displayOrder.steps) || s.description }}</p>

                <p v-if="s.kind !== 'delivery' && s.is_fallback" class="pod-provenance source-tag fallback">
                  {{ t("work.track.provenanceFallback") }}
                </p>
                <p v-else-if="s.kind !== 'delivery' && s.provenance === 'manual_verified'" class="pod-provenance source-tag">
                  {{ t("work.track.provenanceManual") }}
                </p>
                <p v-if="s.confirmed_by && !s.is_fallback" class="pod-provenance" :class="{ auto: s.confirmation_mode === 'full_auto' || s.confirmation_mode === 'step_authorized' }">
                  <NavIcon v-if="s.confirmation_mode === 'full_auto' || s.confirmation_mode === 'step_authorized'" name="zap" :size="11" />{{ stepConfirmLabel(s) }}
                </p>
                <p v-else-if="displayOrder.frozen?.step === s.id && displayOrder.frozen.confirmation_mode === 'full_auto' && displayOrder.frozen.by" class="pod-provenance auto">
                  <NavIcon name="zap" :size="11" />{{ t("ledger.stepBadge.autoSent", { by: actorLabel(displayOrder.frozen.by) }) }}
                </p>
                <div v-if="s.receipt_modified || s.sub_order?.has_fallback || (s.state !== 'done' && !displayOrder.goal_met && (s.kind !== 'delivery' || (s.capabilities?.length || 0) > 1 || (s.needs_confirm && !['action', 'sub_order'].includes(s.kind))))" class="pod-badges">
                  <span v-if="s.receipt_modified" class="badge confirm">{{ t("work.receipts.modified") }}</span>
                  <span v-if="s.state !== 'done' && !displayOrder.goal_met && s.kind !== 'delivery'" class="badge seal"><NavIcon v-if="['capture', 'action'].includes(s.kind)" name="lock" :size="11" />{{ kindLabels[s.kind] }}</span>
                  <span v-if="s.state !== 'done' && !displayOrder.goal_met && (s.capabilities?.length || 0) > 1" class="badge seal">{{ t("work.track.badgeCapabilities", { count: s.capabilities!.length }) }}</span>
                  <span v-if="s.sub_order?.has_fallback" class="badge soft">{{ t('work.sub.fallback') }}</span>
                  <span v-if="s.state !== 'done' && !displayOrder.goal_met && s.needs_confirm && !['action', 'sub_order'].includes(s.kind)" class="badge confirm">{{ t("work.track.badgeConfirm") }}</span>
                </div>
                <div
                  v-if="s.state !== 'done' && !displayOrder.goal_met && (s.optional || s.stoppable || s.skill || s.prompt) && (selected === s.id || (!isHistorical && ['waiting', 'pending', 'todo'].includes(lampState(s))))"
                  class="pod-meta-line"
                >
                  <span v-if="s.optional">{{ t("work.track.badgeOptional") }}</span>
                  <span v-if="s.stoppable" class="meta-good" :title="t('work.track.badgeStoppableTitle')">{{ t("work.track.badgeStoppable") }}</span>
                  <span v-if="s.skill" class="meta-icon"><NavIcon name="skills" :size="11" />{{ s.skill }}</span>
                  <span v-if="s.prompt" class="meta-icon"><NavIcon name="file-text" :size="11" />{{ t("work.track.badgePrompt") }}</span>
                </div>

                <!-- Always show active waiting/pending or selected pod details -->
                <div
                  v-if="selected === s.id || (!isHistorical && ['waiting', 'pending', 'todo'].includes(lampState(s)))"
                  class="pod-detail"
                  @click.stop
                >
                  <EvidenceTime v-if="displayOrder.frozen?.step === s.id" :item="displayOrder.frozen" />
                  <EvidenceTime :item="s" />
                  <ReceiptPanel :step="s" :editable="!readOnly && s.state === 'todo' && !displayOrder.frozen"
                    :busy="busy" :assistant-running="running" :root="trial ? undefined : root" :revision="isHistorical ? displayOrder.revision : undefined"
                    :attachments="files" :modified-warning="modifiedWarning"
                    @change="modifiedWarning = false; modificationNote = ''"
                    @adopt="perform($event.receipt_ids || s.step_open ? 'complete' : 'deliver', s, {
                      ...$event, confirm_modified_receipt: modifiedWarning, modification_note: modificationNote })">
                  <div class="manual-box">
                    <label class="btn sm delivery-picker">
                      {{ t("work.track.addFile") }}
                      <input type="file" multiple :disabled="busy" @change="addFiles" />
                    </label>
                    <div class="delivery-files">
                      <div v-for="(file, index) in files" :key="file.name">
                        <span>{{ file.name }}</span>
                        <button type="button" class="btn ghost compact" :disabled="busy"
                          @click="files.splice(index, 1); deliveryError = ''">{{ t("work.track.removeFile") }}</button>
                      </div>
                      <p v-if="deliveryError" class="error" role="alert">{{ deliveryError }}</p>
                      <template v-if="modifiedWarning">
                        <p role="alert" class="error">{{ t("work.receipts.warning") }}</p>
                        <label class="field">{{ t("work.receipts.note") }}<input v-model="modificationNote" /></label>
                      </template>
                    </div>
                  </div>
                  </ReceiptPanel>
                  <div v-if="s.kind === 'sub_order'">
                    <SubOrderCard :order="displayOrder" :step="s" :sid="sid" :readonly="readOnly" :trial="!!trial" @changed="emit('changed', undefined, $event)" @redo="relightOpen[s.id] = true; relightReason = ''" />
                    <button v-if="!readOnly && s.state === 'todo' && s.optional && !displayOrder.frozen && !s.sub_order?.frozen" class="btn ghost compact" :disabled="busy" @click="perform('skip', s, { reason: t('work.track.skipBySelf') })">{{ t('work.track.skipStep') }}</button>
                    <ArtifactPreview v-for="f in s.files" :key="f.sha256 + f.filename" :root="root" :file="f" :revision="displayOrder.revision" />
                  </div>
                  <div v-else-if="readOnly" class="done-detail">
                    <StepVerificationCard :verification="s.verification" />
                    <p v-if="s.kind === 'delivery' && s.evidence?.provisional === true" class="provisional-text">{{ t("work.provisional") }} · {{ s.evidence.provisional_note }}</p>
                    <div v-if="stepSummaryText(s)" class="fact-md-wrap">
                      <div class="fact-md" :class="{ 'fact-md-clamped': isLongStepNote(stepSummaryText(s)) && !expandedNotes[s.id] }">
                        <MarkdownText :source="stepSummaryText(s)" />
                      </div>
                      <button v-if="isLongStepNote(stepSummaryText(s))" type="button" class="link-btn note-toggle" @click="expandedNotes[s.id] = !expandedNotes[s.id]">
                        {{ expandedNotes[s.id] ? t("work.track.collapseFullNote") : t("work.track.expandFullNote") }}
                      </button>
                    </div>
                    <ArtifactPreview
                      v-for="f in s.files"
                      :key="f.sha256 + f.filename"
                      :root="root"
                      :file="f"
                      :sub-badge="artifactSubBadge(s, f)"
                      :revision="displayOrder.revision"
                      :initially-open="s.kind === 'capture' && selected === s.id"
                    />
                  </div>

                  <!-- Pending receipt (thermodynamic irreversibility: no blind redo/resubmit) -->
                  <div v-else-if="lampState(s) === 'pending'" class="trial-box">
                    <p>
                      {{ t("work.track.pendingPrefix") }}<template v-if="displayOrder.frozen?.request"> (<code>{{ displayOrder.frozen.request }}</code>)</template>{{ t("work.track.pendingSuffix") }}
                    </p>
                    <div class="trial-btns" style="flex-wrap: wrap">
                      <button class="btn primary sm" :disabled="busy" @click="perform('reconcile', s)">
                        {{ t("work.track.reconcileReadOnly") }}
                      </button>
                      <ConfirmButton
                        v-if="!trial"
                        :label="t('work.track.abortAndRemove')"
                        btn-class="btn sm"
                        :confirm-text="t('work.track.confirmRemove')"
                        :message="t('work.track.abortAndRemoveMsg', { label: s.label })"
                        @confirm="closeFrom(s)"
                      />
                      <button
                        v-if="!trial"
                        class="btn ghost sm"
                        type="button"
                        :disabled="busy"
                        @click="resolveOpen[s.id] = !resolveOpen[s.id]"
                      >
                        {{ resolveOpen[s.id] ? t("work.track.hideResolvePending") : t("work.track.openManualResolve") }}
                      </button>
                    </div>
                    <div v-if="!trial && resolveOpen[s.id]" class="manual-box">
                      <label class="field">
                        {{ t("work.track.resolvePendingOutcomeLabel") }}
                        <select v-model="resolveOutcome">
                          <option value="confirmed_done">{{ t("work.track.resolvePendingDoneOpt") }}</option>
                          <option value="confirmed_not_applied">{{ t("work.track.resolvePendingNotAppliedOpt") }}</option>
                        </select>
                      </label>
                      <label class="field">
                        {{ t("work.track.resolvePendingNoteLabel") }}
                        <input v-model="resolveNote" :placeholder="t('work.track.resolvePendingNotePlaceholder')" />
                      </label>
                      <button
                        class="btn primary sm"
                        type="button"
                        :disabled="busy || !resolveNote.trim()"
                        @click="submitResolvePending(s, displayOrder.frozen?.request || '')"
                      >
                        {{ t("work.track.submitManualResolve") }}
                      </button>
                    </div>
                  </div>

                  <!-- Waiting human gate / action preview confirm -->
                  <div v-else-if="lampState(s) === 'waiting' && !displayOrder.frozen" class="trial-box">
                    <p v-if="!trial" class="archive-vis-hint muted">
                      {{ t(displayOrder.visibility === "private" ? "work.opening.privateDialogue" : "work.opening.sharedDialogue") }}
                    </p>
                    <template v-if="s.kind === 'action'">
                      <PriorExecutionNotice :prior="displayOrder.preview?.prior_executions" />
                      <p v-if="displayOrder.preview?.capability_title" class="gate-cap-tag">{{ displayOrder.preview.capability_title }}</p>
                      <p class="gate-lead">{{ t("work.track.gateActionLead") }}</p>
                      <ActionComparison v-if="displayOrder.preview" :preview="displayOrder.preview" />
                      <div class="trial-btns" style="margin-top: 10px; flex-wrap: wrap">
                        <button
                          class="btn primary sm"
                          :disabled="busy"
                          @click="perform('submit', s, { token: displayOrder.preview?.token, keep_open: keepStepOpen(s, displayOrder.preview) })"
                        >
                          {{ t(keepStepOpen(s, displayOrder.preview) ? "work.track.confirmOnce" : "work.track.confirmExecute") }}
                        </button>
                        <button
                          v-if="!trial && keepStepOpen(s, displayOrder.preview)"
                          class="btn warm sm"
                          type="button"
                          :disabled="busy"
                          :title="t('work.track.confirmAutoStepTitle')"
                          @click="perform('submit', s, { token: displayOrder.preview?.token, keep_open: true, auto_step: true })"
                        >
                          {{ t("work.track.confirmAutoStep") }}
                        </button>
                        <button
                          v-if="!trial && (!displayOrder.preview?.prepared?.parameters || editableFields.length)"
                          class="btn sm"
                          type="button"
                          :disabled="busy"
                          @click="openActionEdit"
                        >
                          {{ editActionOpen ? t("work.track.cancelEdit") : t("work.track.editAndExecute") }}
                        </button>
                        <button class="btn sm" type="button" :disabled="busy" @click="rejectOpen[s.id] = !rejectOpen[s.id]; editActionOpen = false">
                          {{ rejectOpen[s.id] ? t("work.track.cancelReturn") : t("work.track.returnForEdit") }}
                        </button>
                      </div>
                      <p v-if="!trial && keepStepOpen(s, displayOrder.preview)" class="muted">
                        {{ t("work.track.authorizationScope", { names: writeLabels(s) || displayOrder.preview?.capability_title || s.label }) }}
                      </p>
                      <button v-if="s.step_open && s.executions?.length" class="btn ghost compact" type="button"
                        :disabled="busy" @click="perform('complete', s)">
                        {{ t("work.track.finishWithoutPreview") }}
                      </button>
                      <div v-if="editActionOpen && !trial" class="manual-box">
                        <template v-if="displayOrder.preview?.prepared?.parameters">
                          <label v-for="f in editableFields" :key="f.name" class="field">{{ f.label }}
                            <ParameterInput v-model="editedParameters[f.name]" :field="f" />
                          </label>
                        </template>
                        <label v-else class="field">
                          {{ t("work.track.proposalLabel") }}
                          <textarea v-model="editJson" rows="5" :placeholder="t('work.track.proposalPlaceholder')" />
                        </label>
                        <button
                          class="btn primary sm"
                          type="button"
                          :disabled="busy || (!displayOrder.preview?.prepared?.parameters && !editJson.trim())"
                          @click="submitProposal(s, 'submit')"
                        >
                          {{ t("work.track.editAndExecute") }}
                        </button>
                      </div>
                    </template>
                    <template v-else>
                      <p class="gate-lead">{{ t("work.track.gateDeliveryLead") }}</p>
                      <p v-if="s.kind === 'delivery' && s.evidence?.provisional === true" class="provisional-text">{{ t("work.provisional") }} · {{ s.evidence.provisional_note }}</p>
                    <div v-if="s.summary || s.receipt_summary" class="fact-md">
                        <MarkdownText :source="String(s.summary || s.receipt_summary)" />
                      </div>
                      <ArtifactPreview v-for="f in s.files" :key="f.sha256 + f.filename" :root="root" :file="f" :initially-open="s.kind === 'capture' && selected === s.id" />
                      <div class="trial-btns" style="margin-top: 10px">
                        <button class="btn primary sm" :disabled="busy" @click="perform('confirm', s)">
                          {{ t("work.track.confirmComplete") }}
                        </button>
                        <button
                          class="btn sm"
                          type="button"
                          @click="rejectOpen[s.id] = !rejectOpen[s.id]"
                        >
                          {{ rejectOpen[s.id] ? t("work.track.cancelReturn") : t("work.track.returnForEdit") }}
                        </button>
                      </div>
                    </template>
                      <div v-if="rejectOpen[s.id]" class="manual-box">
                        <label class="field">
                          {{ t("work.track.returnReasonLabel") }}
                          <input v-model="reason" :placeholder="t('work.track.returnReasonPlaceholder')" />
                        </label>
                        <div class="trial-btns" style="flex-wrap: wrap">
                          <button
                            class="btn danger sm"
                            :disabled="busy || !reason.trim()"
                            @click="perform('redo', s)"
                          >
                            {{ t("work.track.returnAndRevise") }}
                          </button>
                          <button
                            class="btn sm"
                            type="button"
                            :disabled="busy || !reason.trim()"
                            @click="perform('redo', s, {}, { silent: true })"
                          >
                            {{ t("work.track.returnManual") }}
                          </button>
                        </div>
                      </div>
                  </div>

                  <!-- Active todo lamp -->
                  <div v-else-if="lampState(s) === 'todo' && !displayOrder.frozen" class="trial-box">
                    <div
                      v-if="card?.type === 'skip' && card.step === s.id && card.revision === displayOrder.revision"
                      class="skip-proposal"
                    >
                      <p v-if="card.required_step" class="skip-required-notice">{{ t("work.track.skipRequiredNotice") }}</p>
                      <p>{{ t("work.track.skipProposal", { reason: card.reason || "" }) }}</p>
                      <div class="trial-btns">
                        <button
                          class="btn warm sm"
                          :disabled="busy || (card.required_step && !(card.reason || '').trim())"
                          @click="perform('skip', s, { reason: card.reason, ...(card.required_step ? { allow_required: true } : {}) })"
                        >
                          {{ t("work.track.approveSkip") }}
                        </button>
                        <button class="btn ghost sm" type="button" @click="declineSkip">{{ t("work.track.continueStep") }}</button>
                      </div>
                    </div>

                    <div v-if="s.step_auto_active && !readOnly && !trial" class="step-auto-bar" role="status">
                      <span class="inline-icon-text"><NavIcon name="zap" :size="12" />{{ t("work.track.stepAutoActiveBar", { by: actorLabel(s.step_auto_by) }) }}</span>
                      <button
                        class="btn ghost compact"
                        type="button"
                        :disabled="busy"
                        @click="perform('revoke_auto', s, {}, { silent: true })"
                      >
                        {{ t("work.track.revokeAutoStep") }}
                      </button>
                    </div>

                    <div v-if="s.executions?.length" class="step-exec-log">
                      <div class="step-exec-head">
                        <strong>{{ t("work.track.executionsTitle", { count: s.executions.length }) }}</strong>
                        <button
                          v-if="s.step_open && !readOnly"
                          class="btn primary sm"
                          type="button"
                          :disabled="busy"
                          @click="perform('complete', s)"
                        >
                          {{ t("work.track.completeStepBtn") }}
                        </button>
                      </div>
                      <ul class="step-exec-items">
                        <li v-for="(ex, idx) in s.executions" :key="ex.request_id || idx">
                          <span>
                            {{ idx + 1 }}. {{ ex.capability_title || ex.handler || s.label }}
                            <span v-if="ex.confirmation_mode === 'step_authorized'" class="exec-mode-tag">{{ t("ledger.stepBadge.stepAuthTag") }}</span>
                          </span>
                          <small v-if="ex.recorded_at">{{ formatTime(ex.recorded_at) }}</small>
                        </li>
                      </ul>
                    </div>

                    <button
                      v-if="!trial && !readOnly && s.ready_reads?.length"
                      class="btn warm sm"
                      :disabled="busy"
                      @click="perform('capture', s, { reads: s.ready_reads })"
                    >{{ t("work.track.readTogether", { count: s.ready_reads.length }) }}</button>
                    <template v-if="s.kind === 'capture'">
                      <p>{{ t("work.track.captureDesc") }}</p>
                      <label v-if="(s.capabilities?.length || 0) > 1" class="field" style="margin-bottom: 8px">
                        {{ t("work.track.selectCapability") }}
                        <select :value="activeCapability(s, 'capture')?.handler || ''" @change="selectCapability(s, ($event.target as HTMLSelectElement).value)">
                          <option value="" disabled>{{ t("work.opening.select") }}</option>
                          <option v-for="c in (s.capabilities || []).filter(x => x.kind === 'capture')" :key="c.handler" :value="c.handler">
                            {{ c.connector_name ? `${c.connector_name} · ` : '' }}{{ c.title || c.handler }}
                          </option>
                        </select>
                      </label>
                      <div v-if="activeParamsFor(s, 'capture')?.bound_preview?.length" class="bound-preview-box">
                        <div class="bound-preview-title">{{ t("work.track.boundParamsTitle") }}</div>
                        <dl class="bound-kv">
                          <template v-for="b in activeParamsFor(s, 'capture')!.bound_preview" :key="b.name">
                            <dt>{{ b.label }}</dt>
                            <dd :class="{ error: b.unresolved }" :role="b.unresolved ? 'alert' : undefined">{{ b.value }}<span v-if="b.unit" class="param-unit-inline"> {{ b.unit }}</span></dd>
                          </template>
                        </dl>
                      </div>
                      <div v-if="activeParamsFor(s, 'capture')?.proposal_schema?.length" class="manual-box" style="margin-top: 8px">
                        <div class="bound-preview-title">{{ t("work.track.captureParamsTitle") }}</div>
                        <label v-for="f in activeParamsFor(s, 'capture')!.proposal_schema" :key="f.name" class="field">
                          <span class="field-label-row">
                            <span>{{ f.label }}</span>
                            <span v-if="f.unit" class="field-unit-tag">{{ f.unit }}</span>
                            <span v-if="f.required" class="field-req-tag">{{ t("work.track.requiredMark") }}</span>
                          </span>
                          <small v-if="f.description" class="muted">{{ f.description }}</small>
                          <ParameterInput :key="activeCapability(s)?.handler" v-model="ensureManualProposal(s)[f.name]" :field="f" />
                        </label>
                      </div>
                      <label v-else-if="!activeParamsFor(s)?.proposal_schema && activeParamsFor(s)?.proposal_keys?.length" class="field">
                        {{ t("work.track.proposalLabel") }} {{ activeParamsFor(s)?.proposal_keys?.join(", ") }}
                        <textarea v-model="ensureManualProposal(s).jsonText" rows="3" :placeholder="t('work.track.proposalPlaceholder')" />
                      </label>
                      <div class="trial-btns" style="flex-wrap: wrap">
                        <button
                          class="btn warm sm"
                          :disabled="busy || (!!s.capabilities?.length && !activeCapability(s, 'capture'))"
                          @click="submitProposal(s, 'capture', false)"
                        >
                          {{ t("work.track.captureNow") }}
                        </button>
                        <button
                          v-if="s.optional"
                          class="btn sm"
                          :disabled="busy"
                          @click="perform('skip', s, { reason: t('work.track.skipBySelf') })"
                        >
                          {{ t("work.track.skipStep") }}
                        </button>
                      </div>
                    </template>

                    <template v-else-if="s.kind === 'action'">
                      <template v-if="hasPendingActionReceipt(s)">
                        <details class="more-actions-fold">
                          <summary>{{ t("work.track.moreActions") }}</summary>
                          <p class="more-actions-warn">{{ t("work.track.moreActionsWarn") }}</p>
                          <div class="trial-btns">
                            <button
                              v-if="!trial && sid && !readOnly && modelConfigured !== false"
                              class="btn soft sm"
                              type="button"
                              :disabled="busy || running"
                              @click="askAssistantContinue(s)"
                            >
                              {{ t("work.track.askAssistantContinue") }}
                            </button>
                            <button
                              class="btn sm"
                              type="button"
                              @click="toggleManualPreview(s)"
                            >
                              {{ manualOpen[s.id] ? t("work.track.hideManualProposal") : t("work.track.manualPreview") }}
                            </button>
                            <button
                              v-if="!trial && !isHistorical && displayOrder.can_approve !== false && !downstreamExecutedActions(s.id).length"
                              class="btn ghost sm"
                              type="button"
                              :disabled="busy || !!displayOrder.frozen || !!s.sub_order?.frozen"
                              @click="relightOpen[s.id] = !relightOpen[s.id]; relightReason = ''"
                            >
                              {{ relightOpen[s.id] ? t("work.track.cancelRedo") : t("work.track.redoStep") }}
                            </button>
                            <button
                              v-if="s.optional"
                              class="btn ghost sm"
                              :disabled="busy"
                              @click="perform('skip', s, { reason: t('work.track.skipBySelf') })"
                            >
                              {{ t("work.track.skipStep") }}
                            </button>
                          </div>
                        </details>
                      </template>
                      <template v-else>
                        <p>{{ t("work.track.actionDesc") }}</p>
                        <div class="trial-btns">
                          <button
                            v-if="!trial && sid && !readOnly && modelConfigured !== false"
                            class="btn soft sm"
                            type="button"
                            :disabled="busy || running"
                            @click="askAssistantContinue(s)"
                          >
                            {{ t("work.track.askAssistantContinue") }}
                          </button>
                          <button
                            class="btn sm"
                            type="button"
                            @click="toggleManualPreview(s)"
                          >
                            {{ manualOpen[s.id] ? t("work.track.hideManualProposal") : t("work.track.manualPreview") }}
                          </button>
                          <button
                            v-if="s.optional"
                            class="btn ghost sm"
                            :disabled="busy"
                            @click="perform('skip', s, { reason: t('work.track.skipBySelf') })"
                          >
                            {{ t("work.track.skipStep") }}
                          </button>
                        </div>
                      </template>
                      <p v-if="!trial && sid && !readOnly && modelConfigured === false" class="muted" style="margin: 6px 0 0; font-size: 12px">
                        {{ t("work.track.noModelManualHint") }}
                        <RouterLink to="/me/settings?tab=model">{{ t("work.opening.configureModelLink") }}</RouterLink>
                      </p>
                      <div v-if="manualOpen[s.id]" class="manual-box">
                        <label v-if="(s.capabilities?.length || 0) > 1" class="field" style="margin-bottom: 8px">
                          {{ t("work.track.selectCapability") }}
                          <select :value="activeCapability(s)?.handler || ''" @change="selectCapability(s, ($event.target as HTMLSelectElement).value)">
                            <option value="" disabled>{{ t("work.opening.select") }}</option>
                            <option v-for="c in s.capabilities" :key="c.handler" :value="c.handler">
                              [{{ c.kind === 'action' ? kindLabels.action : kindLabels.capture }}] {{ c.connector_name ? `${c.connector_name} · ` : '' }}{{ c.title || c.handler }}
                            </option>
                          </select>
                        </label>
                        <div v-if="activeParamsFor(s)?.bound_preview?.length" class="bound-preview-box">
                          <div class="bound-preview-title">{{ t("work.track.boundParamsTitle") }}</div>
                          <dl class="bound-kv">
                            <template v-for="b in activeParamsFor(s)!.bound_preview" :key="b.name">
                              <dt>{{ b.label }}</dt>
                              <dd :class="{ error: b.unresolved }" :role="b.unresolved ? 'alert' : undefined">{{ b.value }}<span v-if="b.unit" class="param-unit-inline"> {{ b.unit }}</span></dd>
                            </template>
                          </dl>
                        </div>
                        <template v-if="hasStructuredProposalSchema({ id: s.id, action_params: activeParamsFor(s) })">
                          <template v-if="activeParamsFor(s)?.proposal_schema?.length">
                            <label v-for="f in activeParamsFor(s)!.proposal_schema" :key="f.name" class="field">
                              <span class="field-label-row">
                                <span>{{ f.label }}</span>
                                <span v-if="f.unit" class="field-unit-tag">{{ f.unit }}</span>
                                <span v-if="f.required" class="field-req-tag">{{ t("work.track.requiredMark") }}</span>
                              </span>
                              <small v-if="f.description" class="muted">{{ f.description }}</small>
                              <ParameterInput :key="activeCapability(s)?.handler" v-model="ensureManualProposal(s)[f.name]" :field="f" />
                            </label>
                          </template>
                          <p v-else-if="!activeParamsFor(s)?.bound_preview?.some(b => b.unresolved)" class="muted" style="margin: 0; font-size: 12px">
                            {{ t("work.track.allParamsBoundHint") }}
                          </p>
                        </template>
                        <label v-else-if="!s.capabilities?.length || activeCapability(s)" class="field">
                          {{ t("work.track.proposalLabel") }} {{ activeParamsFor(s)?.proposal_keys?.join(", ") }}
                          <textarea
                            v-model="ensureManualProposal(s).jsonText"
                            rows="3"
                            :placeholder="t('work.track.proposalPlaceholder')"
                          />
                        </label>
                        <button
                          v-if="activeCapability(s)?.kind === 'capture'"
                          class="btn warm sm"
                          :disabled="busy"
                          @click="submitProposal(s, 'capture', true)"
                        >
                          {{ t("work.track.captureAndKeepOpen") }}
                        </button>
                        <button
                          v-else
                          class="btn warm sm"
                          :disabled="busy || (!!s.capabilities?.length && !activeCapability(s))"
                          @click="submitProposal(s, 'prepare')"
                        >
                          {{ t("work.track.generatePreview") }}
                        </button>
                      </div>
                    </template>

                    <template v-else>
                      <p v-if="!manualOpen[s.id]">{{ t("work.track.deliveryDesc") }}</p>
                      <div class="trial-btns">
                        <button
                          v-if="!trial && sid && !readOnly && modelConfigured !== false"
                          class="btn soft sm"
                          type="button"
                          :disabled="busy || running"
                          @click="askAssistantContinue(s)"
                        >
                          {{ t("work.track.askAssistantContinue") }}
                        </button>
                        <button
                          class="btn sm"
                          type="button"
                          @click="manualOpen[s.id] = !manualOpen[s.id]; if (manualOpen[s.id]) revealDelivery()"
                        >
                          {{ manualOpen[s.id] ? t("work.track.hideManualDelivery") : t("work.track.manualDelivery") }}
                        </button>
                        <button
                          v-if="s.optional"
                          class="btn ghost sm"
                          :disabled="busy"
                          @click="
                            perform('skip', s, {
                              reason: card?.revision === displayOrder.revision ? card.reason : t('work.track.skipBySelf'),
                            })
                          "
                        >
                          {{ t("work.track.skipStep") }}
                        </button>
                      </div>
                      <p v-if="!trial && sid && !readOnly && modelConfigured === false" class="muted" style="margin: 6px 0 0; font-size: 12px">
                        {{ t("work.track.noModelManualHint") }}
                        <RouterLink to="/me/settings?tab=model">{{ t("work.opening.configureModelLink") }}</RouterLink>
                      </p>
                      <div v-if="manualOpen[s.id]" class="manual-box">
                        <template v-if="s.kind === 'delivery' && !trial">
                          <label class="provisional-check"><input type="checkbox" v-model="provisional" />{{ t("work.provisional") }}</label>
                          <input v-if="provisional" v-model="provisionalNote" class="provisional-note" :placeholder="t('work.provisionalNote')" />
                        </template>
                        <label class="field">
                          {{ t("work.track.deliverySummaryLabel") }}
                          <textarea v-model="summary" :disabled="busy" rows="3" @input="deliveryError = ''" :placeholder="t('work.track.deliverySummaryPlaceholder')" />
                        </label>
                        <label class="btn sm delivery-picker">
                          {{ t("work.track.addFile") }}
                          <input type="file" multiple :disabled="busy" @change="addFiles" />
                        </label>
                        <div class="delivery-files">
                          <div v-for="(file, index) in files" :key="file.name">
                            <span>{{ file.name }}</span>
                            <button type="button" class="btn ghost compact" :disabled="busy"
                              @click="files.splice(index, 1); deliveryError = ''">{{ t("work.track.removeFile") }}</button>
                          </div>
                          <small role="status" v-if="outstanding.length">{{ t("work.track.needFiles", { files: describeFiles(outstanding, t("work.filesOr"), t("work.listSep"), t("work.anyFileLabel")) }) }}</small>
                          <small v-else-if="files.length">{{ t("work.track.filesReady") }}</small>
                          <p v-if="deliveryError" class="error" role="alert">{{ deliveryError }}</p>
                        </div>
                        <button
                          class="btn primary sm delivery-submit"
                          :disabled="busy || !files.length || !!outstanding.length || (provisional && !provisionalNote.trim())"
                          @click="perform('deliver', s, { data: { summary, ...(provisional ? { provisional: true, provisional_note: provisionalNote.trim() } : {}) } })"
                        >
                          {{ t("work.track.submitDelivery") }}
                        </button>
                      </div>
                    </template>
                  </div>

                  <!-- Done / Skipped / Grey expanded evidence -->
                  <div v-else-if="selected === s.id" class="done-detail">
                    <StepVerificationCard :verification="s.verification" />
                    <p v-if="s.kind === 'delivery' && s.evidence?.provisional === true" class="provisional-text">{{ t("work.provisional") }} · {{ s.evidence.provisional_note }}</p>
                    <div v-if="stepSummaryText(s)" class="fact-md-wrap">
                      <div class="fact-md" :class="{ 'fact-md-clamped': isLongStepNote(stepSummaryText(s)) && !expandedNotes[s.id] }">
                        <MarkdownText :source="stepSummaryText(s)" />
                      </div>
                      <button v-if="isLongStepNote(stepSummaryText(s))" type="button" class="link-btn note-toggle" @click="expandedNotes[s.id] = !expandedNotes[s.id]">
                        {{ expandedNotes[s.id] ? t("work.track.collapseFullNote") : t("work.track.expandFullNote") }}
                      </button>
                    </div>
                    <ArtifactPreview v-for="f in s.files" :key="f.sha256 + f.filename" :root="root" :file="f" :sub-badge="artifactSubBadge(s, f)" :initially-open="s.kind === 'capture' && selected === s.id" />
                  </div>

                  <!-- Secondary lamp actions (hidden in historical snapshot mode) -->
                  <div v-if="!trial && !isHistorical && selected === s.id" class="pod-foot-links">
                    <template v-if="(s.state === 'done' || s.state === 'skipped' || (s.state === 'todo' && Boolean(s.receipts?.length) && !hasPendingActionReceipt(s))) && displayOrder.can_approve !== false">
                      <button
                        v-if="!downstreamExecutedActions(s.id).length"
                        class="relight"
                        type="button"
                        :disabled="busy || !!displayOrder.frozen || !!s.sub_order?.frozen"
                        @click="
                          relightOpen[s.id] = !relightOpen[s.id];
                          relightReason = '';
                        "
                      >
                        <NavIcon v-if="!relightOpen[s.id]" name="refresh" :size="12" />{{ relightOpen[s.id] ? t("work.track.cancelRedo") : t("work.track.redoStep") }}
                      </button>
                      <span
                        v-else
                        class="relight-locked"
                        :title="t('work.track.redoLockedByAction', { actions: downstreamExecutedActions(s.id).join(t('work.listSep')) })"
                      >
                        <NavIcon name="lock" :size="11" />{{ t("work.track.redoLockedByAction", { actions: downstreamExecutedActions(s.id).join(t("work.listSep")) }) }}
                      </span>
                    </template>
                    <button class="link-btn" type="button" @click="loadHistory(s.id)">{{ t("work.track.stepHistory") }}</button>
                    <button
                      v-if="!readOnly && s.state === 'todo' && !s.optional && !displayOrder.frozen && !s.sub_order?.frozen && displayOrder.can_write !== false"
                      class="link-btn"
                      type="button"
                      :disabled="busy"
                      @click="skipOpen[s.id] = !skipOpen[s.id]; skipReason = ''"
                    >
                      {{ skipOpen[s.id] ? t("work.cancel") : t("work.track.skipRequiredBtn") }}
                    </button>
                    <ConfirmButton
                      v-if="!readOnly && s.state !== 'done' && s.state !== 'skipped' && !s.sub_order?.frozen && displayOrder.can_write !== false"
                      :label="t(s.can_close_without_write ? 'work.track.finishWithoutWrite' : 'work.track.removeStepAndAfter')"
                      :btn-class="s.can_close_without_write ? 'btn ghost compact' : 'link-btn'"
                      :confirm-text="t(s.can_close_without_write ? 'chat.confirm' : 'work.track.confirmRemove')"
                      :message="t(s.can_close_without_write ? 'work.track.finishWithoutWriteMsg' : 'work.track.removeStepMsg', { label: s.label })"
                      @confirm="closeFrom(s)"
                    />
                  </div>

                  <!-- Explicit human confirmation box for skipping a required step -->
                  <div v-if="!trial && !isHistorical && skipOpen[s.id] && s.state === 'todo' && !s.optional && !displayOrder.frozen" class="manual-box">
                    <p class="skip-required-notice">{{ t("work.track.skipRequiredNotice") }}</p>
                    <label class="field">
                      {{ t("work.track.skipReasonLabel") }}
                      <input v-model="skipReason" :placeholder="t('work.track.skipReasonPlaceholder')" />
                    </label>
                    <div class="trial-btns" style="flex-wrap: wrap">
                      <button
                        class="btn warm sm"
                        type="button"
                        :disabled="busy || !skipReason.trim()"
                        @click="perform('skip', s, { reason: skipReason.trim(), allow_required: true }); skipOpen[s.id] = false"
                      >
                        {{ t("work.track.approveSkip") }}
                      </button>
                      <button class="btn ghost sm" type="button" @click="skipOpen[s.id] = false">{{ t("work.cancel") }}</button>
                    </div>
                  </div>

                  <!-- Safe confirmation box before cascade relight -->
                  <div v-if="!trial && !isHistorical && relightOpen[s.id] && !downstreamExecutedActions(s.id).length" class="manual-box">
                    <p class="relight-warn">
                      {{ t("work.track.redoWarnPrefix", { label: s.label }) }}<template v-if="downstreamLabels(s.id).length"
                        >{{ t("work.track.redoWarnDownstream") }}<strong>{{ downstreamLabels(s.id).join(t("work.listSep")) }}</strong></template
                      >{{ t("work.track.redoWarnSuffix") }}
                    </p>
                    <label class="field">
                      {{ t("work.track.redoReasonLabel") }}
                      <input v-model="relightReason" :placeholder="t('work.track.redoReasonPlaceholder')" />
                    </label>
                    <div class="trial-btns" style="flex-wrap: wrap">
                      <button class="btn danger sm" type="button" :disabled="busy" @click="confirmRelight(s, false)">
                        {{ t("work.track.returnAndRevise") }}
                      </button>
                      <button class="btn sm" type="button" :disabled="busy" @click="confirmRelight(s, true)">
                        {{ t("work.track.returnManual") }}
                      </button>
                      <button class="btn ghost sm" type="button" @click="relightOpen[s.id] = false">{{ t("work.cancel") }}</button>
                    </div>
                  </div>
                </div>
                </template>
              </div>
            </article>
          </template>
        </div>

        <div
          v-if="!trial && !readOnly && (displayOrder.closed_steps?.length || displayOrder.not_reached_steps?.length)"
          class="restore-strip"
        >
          <button
            v-for="s in [...displayOrder.closed_steps, ...displayOrder.not_reached_steps]"
            :key="s.id"
            class="btn sm"
            :disabled="busy"
            @click="perform('restore', s)"
          >
            {{ t("work.track.restoreToStep", { label: s.label }) }}
          </button>
        </div>
      </div>

    </div>

    <div v-if="displayOrder.recommended_skills?.length" class="skills-strip">
      {{ t("work.track.recommendedSkills", { skills: displayOrder.recommended_skills.join(t("work.listSep")) }) }}
    </div>

    <footer class="run-foot">
      <div class="run-foot-left">
        <small class="muted run-progress-text">{{ progressText(litCount, displayOrder.steps.filter(s => s.state === "skipped").length, displayOrder.steps.length) }}</small>
      </div>
      <div class="run-foot-actions">
        <button v-if="!trial" class="link-btn" type="button" @click="loadHistory()">{{ t("work.track.history") }}</button>
        <template v-if="!trial && !isHistorical">
          <span
            v-if="displayOrder.frozen"
            class="muted"
            style="font-size: 12px"
            :title="t('work.track.frozenDeleteTitle')"
          >
            {{ t("work.track.frozenNoDelete") }}
          </span>
          <ConfirmButton
            v-else-if="displayOrder.can_write !== false"
            :label="t('work.track.deleteOrder')"
            btn-class="link-btn danger"
            :confirm-text="t('work.track.confirmDeleteOrder')"
            :message="t('work.track.deleteOrderMsg')"
            @confirm="deleteOrder"
          />
        </template>
        <template v-if="displayOrder.goal_met && !trial && !isHistorical">
          <button v-if="displayOrder.can_write !== false" class="btn soft sm" :disabled="distilling" :aria-busy="distilling" @click="distill">{{ distilling ? t("work.track.distilling") : t("work.track.distillSkill") }}</button>
          <button
            class="btn primary sm"
            type="button" @click="downloadFile(exportPath(displayOrder.kind, displayOrder.order_id), t('work.exportFilename', { id: displayOrder.order_id.slice(0, 8) })).catch(e => error = e instanceof Error ? e.message : t('work.downloadFailed'))">{{ t("work.exportResult") }}</button>
        </template>
      </div>
    </footer>

    <!-- History Modal with Time-Travel -->
    <div
      v-if="history"
      class="modal-mask"
      role="dialog"
      aria-modal="true"
      :aria-label="t('work.track.historyModalAria')"
      @click.self="history = null"
      @keydown.escape="history = null"
    >
      <div class="modal-panel modal-wide">
        <header class="modal-head">
          <div>
            <h3 class="modal-title">{{ t("work.track.history") }}</h3>
            <p class="muted" style="margin: 2px 0 0; font-size: 12px">{{ t("work.track.historyModalHint") }}</p>
          </div>
          <button class="btn ghost icon-btn" type="button" :aria-label="t('work.close')" @click="history = null"><NavIcon name="close" :size="15" /></button>
        </header>
        <div class="modal-body history-list">
          <p v-if="!history.length" class="muted">{{ t("work.track.noHistory") }}</p>
          <p v-else class="muted history-folded-note">{{ t("work.track.historyInternalFolded") }}</p>
          <article v-for="h in history.filter(isBusinessHistory)" :key="h.revision + ':' + h.at" class="business-history-row">
            <time class="muted" :title="formatTimeWithZone(h.at)">{{ formatTime(h.at) }}</time>
            <span class="history-description">{{ actorLabel(h.by) }} · {{ historyActionLabel(h, stepLabelMap) }}<template v-if="h.stage && !historyIncludesStage(h)"> · {{ stepLabelMap[h.stage] || h.stage }}</template></span>
            <button type="button" class="btn ghost compact" @click="openSnapshot(h.revision)">{{ t("work.track.viewRevision", { rev: h.revision }) }}</button>
          </article>
          <button v-if="moreHistory" class="btn ghost sm" type="button" @click="loadHistory(historyStep, true)">
            {{ t("work.track.loadMoreHistory") }}
          </button>
        </div>
      </div>
    </div>

    <!-- Distilled Skill Draft Modal -->
    <div
      v-if="draft"
      class="modal-mask"
      role="dialog"
      aria-modal="true"
      :aria-label="t('work.track.distillModalAria')"
      @click.self="draft = null"
      @keydown.escape="draft = null"
    >
      <div class="modal-panel">
        <header class="modal-head">
          <h3 class="modal-title">{{ t("work.track.distillModalTitle") }}</h3>
          <button class="btn ghost icon-btn" type="button" :aria-label="t('work.close')" @click="draft = null"><NavIcon name="close" :size="15" /></button>
        </header>
        <div class="modal-body">
          <p v-if="draft.warning" class="muted" style="margin: 0 0 8px; font-size: 12px">{{ draft.warning }}</p>
          <p v-if="draftError" class="error" style="margin: 0 0 8px">{{ draftError }}</p>
          <div class="form-grid-2">
            <label class="field">{{ t("work.track.skillNameLabel") }}<input v-model="draft.name" /></label>
            <label class="field">{{ t("work.track.skillTitleLabel") }}<input v-model="draft.title" /></label>
          </div>
          <label class="field">{{ t("work.track.skillBodyLabel") }}<textarea v-model="draft.body" rows="10" /></label>
        </div>
        <footer class="modal-foot">
            <button class="btn ghost" type="button" :disabled="draftSaving" @click="draft = null">{{ t("work.cancel") }}</button>
            <button
              class="btn primary"
              type="button"
              :disabled="draftSaving || !draft.name?.trim() || !draft.body?.trim()"
              @click="saveSkill"
            >
              {{ draftSaving ? t("work.track.savingSkill") : t("work.track.saveToPersonalPool") }}
            </button>
        </footer>
      </div>
    </div>
  </section>
</template>

<style scoped src="./lamp-canvas.css"></style>
<style scoped>
.sub-breadcrumb { display: flex; flex-wrap: wrap; gap: 8px; align-items: baseline; padding: 12px 16px; font-size: 12px; overflow-wrap: anywhere; border-bottom: 1px solid var(--line); background: var(--card); }
.sub-breadcrumb > * { max-width: 100%; }
.run-summary {
  flex: 0 0 auto;
  max-height: 32%;
  overflow-y: auto;
  overflow-wrap: anywhere;
  background: var(--card);
}
.run-banner-actions {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.btn-copy-handoff {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 6px;
  border: 1px solid rgba(30, 27, 24, 0.14);
  background: rgba(255, 255, 255, 0.86);
  color: inherit;
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1.5;
  white-space: nowrap;
  cursor: pointer;
  flex-shrink: 0;
  transition: background 140ms ease, border-color 140ms ease;
}
.btn-copy-handoff:hover {
  background: #ffffff;
  border-color: rgba(30, 27, 24, 0.24);
}
.run-banner.done .btn-copy-handoff {
  border-color: #b9dec6;
  color: #1a5c39;
}
.external-exception-bar {
  flex: 0 0 auto;
  display: grid;
  gap: 3px;
  padding: 7px 16px;
  background: #fbf3e7;
  border-bottom: 1px solid #e6cfa9;
  color: #7c4410;
  font-size: 12px;
}
.external-exception-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.external-exception-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: #8a4b12;
}
.external-exception-pill {
  padding: 1px 7px;
  border-radius: 5px;
  background: rgba(255, 255, 255, 0.86);
  border: 1px solid #e6cfa9;
  color: #8a4b12;
  font-size: 11px;
  font-weight: 500;
  white-space: nowrap;
}
.external-exception-counts {
  color: #7c4410;
  font-size: 11.5px;
}
.run-subject {
  padding: 6px 16px;
  border-bottom: 1px solid var(--line);
  background: var(--card);
}
.run-stage {
  --ink: #1e1b18;
  --ink-soft: #3b3630;
  --muted: #645d53;
  --muted-light: #8d8579;
  --line: #e7e1d6;
  --line-strong: #d8d0c2;
  --canvas: #f6f3ed;
  --card: #ffffff;
  --surface-soft: #faf7f2;
  --brand: #8a4b12;
  --brand-soft: #f4e6d3;
  --seal: #3a352e;
  --seal-soft: #efeae0;
  --good: #256c42;
  --good-soft: #e6f3eb;
  --confirm: #c97a16;
  --confirm-soft: #fbf1df;
  --pending: #2d5f7c;
  --pending-soft: #e8f2f7;
  --danger: #b4372f;
  --lamp-off: #d2cbc0;
  --shadow-pod: 0 1px 2px rgba(24, 21, 17, 0.04);
  --shadow-pod-active: 0 3px 12px -4px rgba(138, 75, 18, 0.16), 0 0 0 1px rgba(138, 75, 18, 0.32);
  display: flex;
  flex-direction: column;
  flex: 1 1 auto;
  min-height: 0;
  height: 100%;
  background: var(--canvas);
}
.run-banner {
  flex: 0 0 auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  padding: 5px 12px 5px 16px;
  min-height: 34px;
  background: #fbf3e7;
  border-bottom: 1px solid #e6cfa9;
  font-size: 12.5px;
  color: #6e3b0e;
}
.jump-current {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  border: 0;
  padding: 4px 0;
  color: inherit;
  background: none;
  font: inherit;
  cursor: pointer;
}
.jump-current span:first-child { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.jump-current:hover span:first-child { text-decoration: underline; }
.run-archive, .instructions { min-width: 0; overflow-wrap: anywhere; }
.run-archive summary { cursor: pointer; white-space: nowrap; }
.run-archive[open] { flex: 1 0 100%; order: 10; padding: 2px 0 4px; }
.archive-chips { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 5px; }
.archive-chip {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 5px;
  background: rgba(255, 255, 255, 0.85);
  border: 1px solid #c2e0cd;
  font-size: 11.5px;
  color: var(--ink);
  max-width: 100%;
  overflow-wrap: anywhere;
}
.instructions summary { font-size: 12px; padding-block: 2px; }
.instructions[open] summary { margin-bottom: 6px; }
.run-banner strong {
  flex-shrink: 0;
}
.run-banner.frozen {
  background: var(--pending-soft);
  border-bottom-color: #c6dce8;
  color: var(--pending);
}
.run-banner.done {
  background: var(--good-soft);
  border-bottom-color: #c2e0cd;
  color: var(--good);
}
.run-banner.warn {
  background: #fdf2ec;
  border-bottom-color: #efc4b0;
  color: #993813;
}
.run-conclusion {
  margin: 0;
  padding: 6px 16px;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--ink);
  background: var(--surface-soft, #faf7f2);
  border-bottom: 1px solid var(--line);
  overflow-wrap: anywhere;
}
.skip-required-notice {
  margin: 0 0 6px;
  padding: 6px 9px;
  border-radius: 6px;
  font-size: 12px;
  line-height: 1.45;
  color: #8c5319;
  background: rgba(182, 124, 52, 0.12);
}
.run-banner.historical {
  background: #fdf4dc;
  border-bottom-color: #e4c986;
  color: #7c510a;
}
.goal-adjust-bar {
  flex: 0 0 auto;
  padding: 10px 16px;
  background: var(--surface-soft);
  border-bottom: 1px solid var(--line);
}
.unresolved-strip {
  flex: 0 0 auto;
  padding: 10px 16px;
  background: #fdf2ee;
  border-bottom: 1px solid #e6bfb4;
  color: #7a291f;
  font-size: 12.5px;
  display: grid;
  gap: 8px;
}
.unresolved-row {
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid #eccbc1;
  color: var(--ink);
}
.lineage-bar {
  flex: 0 0 auto;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 6px 16px;
  background: var(--surface-soft);
  border-bottom: 1px solid var(--line);
}
.lineage-chip {
  font-size: 12px;
  color: var(--brand);
  background: var(--brand-soft);
  padding: 2px 8px;
  border-radius: 5px;
  text-decoration: none;
}
.lineage-chip:hover {
  text-decoration: underline;
}
.run-alert {
  max-height: 15dvh; overflow: auto; overflow-wrap: anywhere;
  margin: 8px 14px 0;
}
.run-body {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  overflow: hidden;
}
.run-canvas {
  min-width: 0;
  scrollbar-gutter: stable both-edges;
  padding: 12px 14px 24px;
}
.run-canvas .lamp-column { width: min(100%, 680px); }
.run-canvas .connector { height: 16px; }
.run-canvas .pod-title { font-size: 14px; overflow-wrap: anywhere; }
.pod-state-label { flex-shrink: 0; }
.lamp-pod.compacted { align-items: center; padding-block: 10px; }
.lamp-pod.done-compact { align-items: center; padding-block: 10px; }
.lamp-pod.done-compact.has-risk { align-items: start; }
.compacted .pod-desc, .compacted .pod-badges:not(:has(.badge.soft)) { display: none; }
.run-canvas .lamp-pod { scroll-margin-top: 12px; }
.compacted:not(.done-compact) .pod-title::after { content: ""; flex-shrink: 0; width: 5px; height: 5px; border: solid var(--muted); border-width: 1.5px 1.5px 0 0; transform: rotate(45deg); }
.pod-title-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
  flex: 1 1 auto;
}
.pod-title-col {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  min-width: 0;
}
.ref-pill {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--good-soft);
  color: #1a5c39;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 11px;
  font-weight: 500;
  line-height: 1.45;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pod-collapsed-meta {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  flex-shrink: 0;
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
}
.pod-state-toggle {
  border: 0;
  background: transparent;
  padding: 2px 6px;
  border-radius: 5px;
  color: var(--good);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  flex-shrink: 0;
  cursor: pointer;
}
.pod-state-toggle:hover {
  background: rgba(37, 108, 66, 0.08);
}
.risk-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 6px;
}
.risk-pill {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 500;
  line-height: 1.45;
}
.risk-pill.tone-warn {
  background: #fbf3e7;
  border: 1px solid #e6cfa9;
  color: #8a4b12;
}
.risk-pill.tone-danger {
  background: #fef2f2;
  border: 1px solid #f3c4c4;
  color: #9e2a2b;
}
.done-clean-body {
  margin-top: 10px;
  display: grid;
  gap: 8px;
}
.done-risk-callout {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  padding: 7px 10px;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.5;
}
.done-risk-callout > svg {
  margin-top: 2px;
  flex-shrink: 0;
}
.done-risk-callout.tone-warn {
  background: #fbf3e7;
  border: 1px solid #e6cfa9;
  color: #7c4410;
}
.done-risk-callout.tone-danger {
  background: #fef2f2;
  border: 1px solid #f3c4c4;
  color: #9e2a2b;
}
.done-files-list {
  display: grid;
  gap: 6px;
}
.done-files-list :deep(.artifact-card) {
  margin-top: 0;
}
.done-endorse-wrap {
  margin-top: 2px;
  padding-top: 8px;
  border-top: 1px solid #efeae0;
  display: grid;
  gap: 8px;
}
.done-endorse-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
}
.endorse-line {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: #5b554d;
  min-width: 0;
}
.endorse-icon {
  color: var(--good);
}
.audit-toggle {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  border: 0;
  background: transparent;
  padding: 2px 4px;
  border-radius: 4px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
}
.audit-toggle:hover {
  color: var(--ink);
  background: rgba(30, 27, 24, 0.04);
}
.audit-chevron {
  transition: transform 140ms ease;
}
.audit-chevron.open {
  transform: rotate(90deg);
}
.audit-drawer {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  display: grid;
  gap: 8px;
  font-size: 12px;
}
.audit-drawer :deep(.evidence-times) {
  margin: 0;
}
.audit-drawer :deep(.verify-card) {
  margin: 0;
}
.audit-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  color: var(--ink-soft);
  line-height: 1.5;
}
.audit-meta-label {
  color: var(--muted);
}
.audit-actions-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding-top: 6px;
  border-top: 1px solid var(--line);
}
.audit-actions-row .relight {
  padding: 0;
}
.audit-actions-row .relight-locked {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.45;
  flex: 1 1 100%;
}
.audit-req-box {
  margin: 0;
  padding: 8px 10px;
  border-radius: 6px;
  background: #ffffff;
  border: 1px solid var(--line);
  color: var(--muted);
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
}
.pod-detail {
  margin-top: 8px;
}
.gate-lead {
  font-weight: 500;
  color: var(--ink) !important;
}
.delivery-picker { position: relative; overflow: hidden; justify-self: start; }
.delivery-picker input { position: absolute; inset: 0; cursor: pointer; width: 100%; height: 100%; opacity: 0; }
.delivery-picker:focus-within { outline: 2px solid var(--brand); }
.delivery-submit { scroll-margin-bottom: 16px; }
.run-canvas { container-type: inline-size; }
@container (max-width: 420px) {
  .run-canvas .lamp-pod { grid-template-columns: 28px minmax(0, 1fr); gap: 9px; padding: 12px; }
  .run-canvas .bulb { width: 26px; height: 26px; }
  .run-canvas .pod-detail,
  .run-canvas .done-clean-body { margin-inline-start: -37px; overflow-wrap: anywhere; }
  .run-canvas .trial-btns button { max-width: 100%; white-space: normal; }
  .run-canvas .manual-box .field { margin: 0; gap: 4px; }
}
.delivery-files { min-width: 0; overflow-wrap: anywhere; }
.delivery-files > div { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 13px; }
.delivery-files button { flex: none; }
.delivery-files small { color: #82430e; }
.manual-box > *, .manual-box input { min-width: 0; max-width: 100%; }
.manual-box {
  grid-template-columns: minmax(0, 1fr);
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line-strong);
  display: grid;
  gap: 8px;
}
.relight-warn {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: #7c3a10;
}
.skip-proposal {
  margin-bottom: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid #ecd1a2;
}
.done-detail {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid #f0ebe2;
}
.fact-md {
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid #ede6da;
  font-size: 13px;
}
.fact-md-wrap { margin-bottom: 4px; }
.fact-md-clamped {
  display: -webkit-box;
  -webkit-line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
  max-height: none;
}
.fact-md-clamped::after {
  display: none;
}
.note-toggle {
  margin-top: 4px;
  font-size: 12px;
}
.more-actions-fold {
  margin-top: 8px;
  padding-top: 6px;
  border-top: 1px dashed var(--line-strong);
  font-size: 12px;
  color: var(--muted);
}
.more-actions-fold > summary {
  cursor: pointer;
  font-weight: 500;
}
.more-actions-warn {
  margin: 6px 0 8px;
  padding: 6px 8px;
  border-radius: 6px;
  background: #fbf3e7;
  color: #7c4410;
  font-size: 12px;
  line-height: 1.45;
}
.history-folded-note {
  margin: 0 0 8px;
  font-size: 12px;
}
.fact-list {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 4px 10px;
  margin: 8px 0 0;
  font-size: 12.5px;
}
.fact-list dt {
  color: var(--muted);
}
.fact-list dd {
  margin: 0;
  word-break: break-word;
  white-space: pre-wrap;
}
.raw-details {
  margin-top: 8px;
  font-size: 11.5px;
  color: var(--muted);
}
.raw-details summary {
  cursor: pointer;
}
.raw-details pre {
  margin: 6px 0 0;
  padding: 8px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid var(--line);
  max-height: 200px;
  overflow: auto;
  font: 11.5px/1.45 ui-monospace, monospace;
  color: var(--ink);
}
.pod-foot-links {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 8px;
  padding-top: 6px;
  border-top: 1px solid #f0ebe2;
}
.pod-foot-links .relight {
  padding: 0;
}
.pod-foot-links .relight-locked {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.45;
  flex: 1 1 100%;
}
.restore-strip {
  margin-top: 14px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  justify-content: center;
}
.skills-strip {
  flex: 0 0 auto;
  padding: 6px 16px;
  font-size: 12px;
  color: var(--muted);
  background: var(--surface-soft);
  border-top: 1px solid var(--line);
}
.run-progress-text {
  font-variant-numeric: tabular-nums;
}
.run-foot {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  flex-wrap: wrap;
  padding: 10px 16px;
  background: #fff;
  border-top: 1px solid var(--line);
}
.run-foot-left,
.run-foot-actions {
  display: flex;
  min-width: 0;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
.history-list {
  display: grid;
  gap: 10px;
}
.history-item {
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
}
.history-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
}
.history-head-right {
  display: flex;
  align-items: center;
  gap: 8px;
}
.approval-holder-notice {
  margin-top: 10px;
  padding: 9px 12px;
  border-radius: 10px;
  background: #fdf4e4;
  border: 1px solid #e7c894;
  color: #7c4410;
  font-size: 12.5px;
  line-height: 1.5;
}
.pod-provenance {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.45;
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.pod-provenance.auto {
  padding: 2px 7px;
  border-radius: 4px;
  background: var(--confirm-soft, #fbf1df);
  color: var(--brand, #8a4b12);
  font-weight: 500;
}
.pod-meta-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 10px;
  margin-top: 7px;
  font-size: 11.5px;
  color: var(--muted-light, #857c70);
}
.pod-meta-line .meta-good {
  color: var(--good, #21663d);
}
.pod-meta-line .meta-icon,
.inline-icon-text {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.relight-locked {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.step-auto-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
  padding: 8px 10px;
  border-radius: 10px;
  background: #e9f6ee;
  border: 1px solid #b8dec6;
  color: #1f643a;
  font-size: 12.5px;
  font-weight: 500;
}
.exec-mode-tag {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 6px;
  border-radius: 4px;
  background: #e9f6ee;
  color: #1f643a;
  font-size: 11px;
  font-weight: 500;
}
.pod-provenance.source-tag {
  display: block;
  width: fit-content;
  max-width: 100%;
  margin: 6px 0 8px;
  padding: 2px 8px;
  border-radius: 5px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  font-weight: 500;
  overflow-wrap: anywhere;
}
.pod-provenance.fallback {
  background: #fbf1df;
  border-color: #efd6aa;
  color: #8a4b12;
}
.bound-preview-box {
  margin: 0 0 10px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  font-size: 12px;
}
.bound-preview-title {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--muted);
  margin-bottom: 5px;
}
.bound-kv {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 3px 10px;
  margin: 0;
}
.bound-kv dt {
  color: var(--muted);
  white-space: nowrap;
}
.bound-kv dd {
  margin: 0;
  color: var(--ink);
  overflow-wrap: anywhere;
}
.param-unit-inline {
  color: var(--muted);
  font-size: 11.5px;
}
.field-label-row {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.field-unit-tag {
  padding: 0 6px;
  border-radius: 4px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  font-size: 11px;
  color: var(--muted);
}
.field-req-tag {
  color: var(--brand);
  font-size: 11px;
  font-weight: 500;
}
</style>

<style scoped>
.provisional-check { display:flex; align-items:center; gap:6px; margin:8px 0; }
.provisional-check input { width:auto; margin:0; }
.provisional-note { width:100%; margin-bottom:8px; }
.provisional-text { overflow-wrap:anywhere; color:var(--accent); }
.gate-cap-tag { margin: 0 0 4px; font-size: 12px; font-weight: 600; color: var(--brand); }
.step-exec-log {
  margin: 0 0 10px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  font-size: 12px;
}
.step-exec-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.step-exec-items {
  list-style: none;
  margin: 6px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.step-exec-items li {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  color: var(--ink-soft);
}
.step-exec-items small {
  color: var(--muted);
  flex: none;
}
</style>
