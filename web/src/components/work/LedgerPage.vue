<script setup lang="ts">
import ArchiveUpdates from "./ArchiveUpdates.vue";
import ReceiptPanel from "./ReceiptPanel.vue";
import EvidenceTime from "./EvidenceTime.vue";
import SubOrderTree from "./SubOrderTree.vue";
import { domainText, openingLocation, visibleTemplateTags } from "../../workApi";
import { downloadFile } from "../../api";
import { t } from "../../i18n";
import ActionComparison from "./ActionComparison.vue";
import OutcomeNotes from "./OutcomeNotes.vue";
import StepVerificationCard from "./StepVerificationCard.vue";
import { delivered, hasProtocolError } from "../../utils/orderOutcome";
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { onBeforeRouteLeave, useRoute, useRouter } from "vue-router";
import { api, formatShortTime, formatTime, formatTimeWithZone, getActor, request, toolTitle } from "../../api";
import {
  del,
  exportPath,
  ledgerDialoguePath,
  ledgerHistoryPath,
  orderPath,
  post,
  progressText,
  sharePath,
  notifyColleague,
  type CatalogueItem,
  type Lamp,
  type LedgerLamp,
  type LedgerRow,
  type Order,
  type WorkDialogue,
} from "../../workApi";
import { historyActionLabel, historyIncludesStage, isBusinessHistory } from "../../utils/evidence";
import {
  actorLabel,
  isHollowReceiptSummary,
  stepAdoptedProtocolError,
  stepBusinessRef,
  stepConfirmLabel,
  stepEndorsementStamp,
  stepEndorsementText,
  stepHasActionExecution,
  stepHasRisk,
} from "../../utils/workStepDisplay";
import ConfirmButton from "../ConfirmButton.vue";
import MarkdownText from "../MarkdownText.vue";
import NavIcon from "../NavIcon.vue";
import ArtifactPreview from "./ArtifactPreview.vue";
import Onboarding from "./Onboarding.vue";
import TemplatePreview from "./TemplatePreview.vue";
import MiniLampStrip from "./MiniLampStrip.vue";
import WorkSubject from "./WorkSubject.vue";
import PriorExecutionNotice from "./PriorExecutionNotice.vue";
import { localizeStepMissing } from "../../utils/workStepDisplay";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

type TabScope = "templates" | "mine" | "enterprise";

const router = useRouter();
const route = useRoute();

const initialTab = (): TabScope => {
  const tabVal = String(route.query.tab || "");
  if (tabVal === "templates" || tabVal === "mine" || tabVal === "enterprise") return tabVal;
  return "templates";
};

// Keep business search terms in the current history entry, not in copied links.
interface LedgerPosition {
  actor: string; tab: TabScope; kind: string; domain: string; q: string; status: string;
  tplDomain: string; tplQuery: string; tag: string; feature?: string; page: number; top: number;
}
const previous: LedgerPosition | undefined = history.state?.ledgerPosition;
const saved = previous?.actor === getActor() && (!route.query.tab || previous.tab === initialTab())
  ? previous : undefined;
const root = ref<HTMLElement>();
const scope = ref<TabScope>(saved?.tab ?? initialTab());
const historyKind = initialTab() === "enterprise" && typeof route.query.history === "string" ? route.query.history : "";
const kind = ref(saved?.kind ?? historyKind);
const domain = ref(saved?.domain ?? "");
const q = ref(saved?.q ?? String(history.state?.orderSearch || ""));
const status = ref(saved?.status ?? (historyKind ? "goal_met" : ""));
const tplDomain = ref(saved?.tplDomain ?? "");
const tplQuery = ref(saved?.tplQuery ?? "");
const page = ref(saved?.page ?? 0);
const more = ref(false);
const loading = ref(false);
const error = ref("");
const items = ref<LedgerRow[]>([]);
const catalog = ref<CatalogueItem[]>([]);
const catalogLoading = ref(false);
const launchingKind = ref("");
const previewItem = ref<CatalogueItem | null>(null);

const detail = ref<Order | null>(null);
const detailAuditOpen = ref<Record<string, boolean>>({});
const moreActions = ref(false);
const archiveScroll = ref<HTMLElement>();
const handoffOpen = ref(false);
const recipient = ref("");
const sending = ref(false);
const handoffResult = ref("");
watch(detail, (next, prev) => {
  if (next && prev && next.order_id === prev.order_id && next.revision === prev.revision) return;
  detailAuditOpen.value = {};
  moreActions.value = false;
  handoffOpen.value = false;
  recipient.value = "";
  handoffResult.value = "";
});
async function handoff() {
  const order = detail.value;
  if (!order || sending.value || !recipient.value.trim()) return;
  sending.value = true;
  handoffResult.value = "";
  try {
    const { sent } = await notifyColleague(order, recipient.value.trim());
    if (detail.value === order) handoffResult.value = sent ? t("ledger.sent") : t("ledger.alreadySent");
  } catch (e) {
    if (detail.value === order) handoffResult.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    sending.value = false;
  }
}
const detailTab = ref<"content" | "history" | "dialogue" | "process">("content");
const detailHistory = ref<Record<string, any>[]>([]);
const historyLoading = ref(false);
const dialogue = ref<WorkDialogue | null>(null);
type ProcessPage = { items: Record<string, any>[]; next_offset: number | null; dialogue: string; tool_records: string };
const process = ref<ProcessPage | null>(null);
let processGeneration = 0;

async function loadProcess(offset = 0) {
  const current = detail.value;
  if (!current) return;
  const generation = ++processGeneration;
  dialogueLoading.value = true;
  dialogueError.value = "";
  try {
    const page = await request<ProcessPage>(ledgerDialoguePath(current.kind, current.order_id) + "?view=process&offset=" + offset);
    if (generation !== processGeneration || current.order_id !== detail.value?.order_id) return;
    if (offset && process.value) page.items = [...process.value.items, ...page.items];
    process.value = page;
  } catch (e) {
    if (generation === processGeneration) dialogueError.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    if (generation === processGeneration) dialogueLoading.value = false;
  }
}
const dialogueLoading = ref(false);
const dialogueError = ref("");
const shareError = ref("");
const detailNotice = ref("");
const copied = ref(false);
const actionBusy = ref(false);
const approveBusy = ref(false);
const returnOpen = ref(false);
const returnStep = ref("");
const returnReason = ref("");

const tag = ref(saved?.tag ?? "");
const feature = ref(saved?.feature ?? "");
const allTags = computed(() => [...new Set([...catalog.value, ...items.value].flatMap(item => item.tags || []).concat(tag.value || []).filter(Boolean))]);
const domains = computed(() => [...new Set(catalog.value.map((c) => c.domain).filter(Boolean))]);
const hasFilters = computed(() => Boolean(tag.value || q.value.trim() || domain.value || kind.value || status.value || feature.value));
const filteredCatalog = computed(() => {
  const kw = tplQuery.value.trim().toLowerCase();
  return catalog.value.filter((item) => {
    if (tag.value && !item.tags?.includes(tag.value)) return false;
    if (tplDomain.value && item.domain !== tplDomain.value) return false;
    if (feature.value === "external" && !item.lamps?.some((l) => l.kind === "capture" || l.kind === "action")) return false;
    if (feature.value === "confirm" && !item.lamps?.some((l) => l.confirm || l.kind === "action")) return false;
    if (feature.value === "delivery" && !item.lamps?.some((l) => l.kind === "delivery")) return false;
    if (!kw) return true;
    const hay = [
      ...(item.tags || []), item.title,
      item.kind,
      item.trigger_hint || "",
      domainText(item.domain),
      ...(item.lamps || []).map((l) => l.label),
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(kw);
  });
});

const detailStepLabels = computed(() => {
  const map: Record<string, string> = {};
  for (const s of detail.value?.steps || []) map[s.id] = s.label;
  for (const s of detail.value?.closed_steps || []) map[s.id] = s.label;
  return map;
});

const detailActionableLamp = computed<Lamp | null>(() => {
  const d = detail.value;
  if (!d || d.historical || d.goal_met || !d.can_approve) return null;
  if (d.frozen?.step) {
    return d.steps.find((s) => s.id === d.frozen?.step) || null;
  }
  if (d.preview?.step) {
    return d.steps.find((s) => s.id === d.preview?.step) || null;
  }
  return d.steps.find((s) => s.waiting_confirm) || null;
});

const returnableSteps = computed<Lamp[]>(() => {
  const d = detail.value;
  if (!d || d.historical || !d.can_approve) return [];
  return d.steps.filter((s) => s.state === "done" || s.state === "skipped" || s.waiting_confirm || d.frozen?.step === s.id);
});

const confirmedByList = computed<string[]>(() => {
  const d = detail.value;
  if (!d) return [];
  const seen = new Set<string>();
  for (const s of d.steps || []) {
    if (s.confirmed_by) seen.add(s.confirmed_by);
  }
  return Array.from(seen);
});

const statusFilterLabels = computed<Record<string, string>>(() => ({
  in_progress: t("ledger.statusFilter.in_progress"),
  pending: t("ledger.statusFilter.pending"),
  goal_met: t("ledger.statusFilter.goal_met"),
}));



function ledgerRowHasExternalAlert(row: LedgerRow): boolean {
  return Boolean(
    (row.external_unadopted_count || 0) > 0 ||
      (row.external_error_count || 0) > 0 ||
      hasProtocolError(row.outcome) ||
      row.status === "frozen" ||
      row.status === "pending" ||
      row.lamps?.some((l) => l.state === "pending"),
  );
}

function isCleanDoneLedgerStep(s: Lamp, d: Order): boolean {
  return s.state === "done" && s.kind !== "sub_order" && d.frozen?.step !== s.id;
}

function ledgerStepSummaryText(s: Lamp): string {
  const manual = String(s.summary || "").trim();
  if (manual) return manual;
  const rcpt = String(s.receipt_summary || "").trim();
  if (!rcpt || isHollowReceiptSummary(s, rcpt)) return "";
  return rcpt;
}

function lampState(lamp: LedgerLamp): string {
  if (lamp.state === "pending") return "pending";
  if (lamp.waiting_confirm) return "waiting";
  return lamp.state || "grey";
}

function confirmationLabel(row: LedgerRow) {
  const rawBy = row.confirmed_by;
  if (row.read_only_completion) return t("ledger.stepBadge.readOnly");
  if (!rawBy) return t("ledger.ownerMeta", { name: actorLabel(row.owner) });
  const by = actorLabel(rawBy);
  if (row.confirmation_mode === "full_auto")
    return t(row.confirmation_event === "sent" ? "ledger.stepBadge.autoDispatched" : "ledger.stepBadge.autoBy", { by });
  if (row.confirmation_mode === "step_authorized") return t("ledger.stepBadge.stepAuthBy", { by });
  if (row.confirmation_event === "pending_resolved") return t("work.track.provenanceManual") + " · " + by;
  if (row.confirmation_event === "user_confirmed") return t("ledger.stepBadge.confirmedBy", { by });
  return t("ledger.stepBadge.manual", { by });
}

function cardBadge(row: LedgerRow): { cls: string; text: string } {
  if (row.status === "goal_met") {
    if (hasProtocolError(row.outcome)) {
      return { cls: "warn", text: t("work.track.bannerArchivedProtocolError") };
    }
    return delivered(row.outcome)
      ? { cls: "done", text: t("ledger.badge.done") }
      : { cls: "archived", text: t("work.outcome.archived") };
  }
  if (row.status === "pending" || row.lamps?.some((l) => l.state === "pending")) {
    return { cls: "pending", text: t("ledger.badge.pending") };
  }
  if (row.lamps?.some((l) => l.waiting_confirm)) {
    return { cls: "waiting", text: t("ledger.badge.waiting") };
  }
  return { cls: "todo", text: t("ledger.badge.todo") };
}

function sourceLabel(s: Lamp) {
  if (s.is_fallback) return t("ledger.stepBadge.fallback");
  if (s.receipt_modified || s.provenance === "modified_receipt") return t("work.receipts.modified");
  if (s.provenance === "manual_verified") return t("work.track.provenanceManual");
  if (s.provenance === "system_issued") return t(s.write_count ? "ledger.systemReceipt" : "ledger.systemRead");
  return s.files?.length ? t("ledger.deliveredFile") : "";
}

function stepStateBadge(s: Lamp, d: Order): { cls: string; text: string } {
  if (d.frozen?.step === s.id) return { cls: "pending", text: d.frozen.confirmation_mode === "full_auto" && d.frozen.by
    ? t("ledger.stepBadge.autoSent", { by: actorLabel(d.frozen.by) }) : t("ledger.stepBadge.pending") };
  if (s.state === "skipped") {
    return {
      cls: "skipped",
      text: s.skip_reason ? t("ledger.stepBadge.skippedReason", { reason: s.skip_reason }) : t("ledger.stepBadge.skipped"),
    };
  }
  if (s.state === "done") {
    if (s.is_fallback) return { cls: "fallback", text: t("ledger.stepBadge.fallback") };
    if (s.kind !== "delivery" && s.provenance === "manual_verified") {
      return { cls: "done", text: t("work.track.provenanceManual") };
    }
    const readOnly = s.kind === "action" && !stepHasActionExecution(s);
    return { cls: "done", text: s.confirmed_by || readOnly ? stepConfirmLabel(s) : t("ledger.stepBadge.done") };
  }
  if (s.waiting_confirm || d.preview?.step === s.id) return { cls: "waiting", text: t("ledger.stepBadge.waiting") };
  if (s.state === "todo") return { cls: "todo", text: t("ledger.stepBadge.todo") };
  return { cls: "grey", text: t("ledger.stepBadge.grey") };
}

async function refreshCatalogue() {
  catalog.value = (await request<{ templates: CatalogueItem[] }>("/api/work/templates")).templates;
}

async function loadDetail(k: string, oid: string, rev?: number, inProgress = false) {
  shareError.value = "";
  const qs = new URLSearchParams();
  if (rev !== undefined) qs.set("revision", String(rev));
  if (inProgress) qs.set("include_in_progress", "1");
  const suffix = qs.toString() ? `?${qs}` : "";
  try {
    return await request<Order>(sharePath(k, oid) + suffix);
  } catch (err) {
    if (!inProgress) {
      // Fallback: participant opening an in-progress order via deep link.
      return await request<Order>(sharePath(k, oid) + `?include_in_progress=1${rev !== undefined ? `&revision=${rev}` : ""}`);
    }
    throw err;
  }
}

watch(
  () => [route.query.kind, route.query.order, route.query.rev, route.query.in_progress],
  async ([k, oid, rev, inProg], _, cleanup) => {
    let active = true;
    cleanup(() => {
      active = false;
    });
    detail.value = null;
    detailTab.value = "content";
    detailHistory.value = [];
    processGeneration++;
    process.value = null;
    dialogueLoading.value = false;
    dialogue.value = null;
    dialogueError.value = "";
    detailNotice.value = "";
    returnOpen.value = false;
    returnStep.value = "";
    returnReason.value = "";
    copied.value = false;
    shareError.value = "";
    if (typeof k !== "string" || typeof oid !== "string") return;
    try {
      const revNum = typeof rev === "string" && rev.trim() ? Number(rev) : undefined;
      const result = await loadDetail(k, oid, Number.isFinite(revNum) ? revNum : undefined, inProg === "1");
      if (active) {
        detail.value = result;
        const reason = String(route.query.resume_reason || "");
        if (reason === "busy") detailNotice.value = t("ledger.resumeReasonBusy");
        else if (reason === "changed") detailNotice.value = t("ledger.resumeReasonChanged");
        else if (reason === "unbound") detailNotice.value = t("ledger.resumeReasonUnbound");
      }
    } catch (e) {
      if (active) shareError.value = e instanceof Error ? e.message : t("work.operationFailed");
    }
  },
  { immediate: true },
);

watch(
  () => route.query.tab,
  (tabParam) => {
    const val = String(tabParam || "");
    if (val === "templates" || val === "mine" || val === "enterprise") {
      scope.value = val;
    }
  },
);

async function selectDetailTab(tab: "content" | "history" | "dialogue" | "process") {
  detailTab.value = tab;
  archiveScroll.value?.scrollTo(0, 0);
  if (!detail.value) return;
  if (tab === "process" && !process.value) return loadProcess();
  const generation = ++processGeneration;
  dialogueLoading.value = false;
  dialogueError.value = "";
  if (tab === "history" && !detailHistory.value.length) {
    historyLoading.value = true;
    try {
      const res = await request<{ events: Record<string, any>[] }>(
        ledgerHistoryPath(detail.value.kind, detail.value.order_id),
      );
      if (generation === processGeneration) detailHistory.value = res.events || [];
    } catch (e) {
      shareError.value = e instanceof Error ? e.message : t("work.operationFailed");
    } finally {
      historyLoading.value = false;
    }
  }
  if (tab === "dialogue" && !dialogue.value) {
    dialogueLoading.value = true;
    dialogueError.value = "";
    try {
      const source = await request<WorkDialogue>(
        ledgerDialoguePath(detail.value.kind, detail.value.order_id),
      );
      if (generation === processGeneration) dialogue.value = source;
    } catch (e) {
      if (generation === processGeneration) dialogueError.value = e instanceof Error ? e.message : t("work.operationFailed");
    } finally {
      if (generation === processGeneration) dialogueLoading.value = false;
    }
  }
}

function jumpToRevision(rev?: number) {
  if (!detail.value) return;
  void router.push({
    path: "/ledger",
    query: {
      kind: detail.value.kind,
      order: detail.value.order_id,
      ...(detail.value.goal_met ? {} : { in_progress: "1" }),
      ...(rev !== undefined && rev !== detail.value.current_revision ? { rev: String(rev) } : {}),
    },
  });
}

function openRelated(k: string, oid: string) {
  void router.push({ path: "/ledger", query: { kind: k, order: oid } });
}

async function copyLink() {
  try {
    await navigator.clipboard.writeText(window.location.href);
    copied.value = true;
  } catch {
    shareError.value = t("ledger.copyLinkFallback");
  }
}

async function startFromTemplate(tpl: CatalogueItem) {
  if (launchingKind.value) return;
  launchingKind.value = tpl.kind;
  error.value = "";
  try {
    await router.push(openingLocation(tpl));
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    launchingKind.value = "";
  }
}

async function approveCurrentLamp() {
  const d = detail.value;
  const lamp = detailActionableLamp.value;
  if (!d || !lamp || approveBusy.value) return;
  approveBusy.value = true;
  shareError.value = "";
  detailNotice.value = "";
  try {
    const base = orderPath(d.kind, d.order_id);
    if (d.frozen?.step === lamp.id) {
      await post(base + `/actions/${encodeURIComponent(lamp.id)}/reconcile`, {});
      detailNotice.value = t("ledger.noticeReconciled", { label: lamp.label });
    } else if (d.preview?.step === lamp.id) {
      await post(base + `/actions/${encodeURIComponent(lamp.id)}/submit`, { token: d.preview.token });
      detailNotice.value = t("ledger.noticeExecuted", { label: lamp.label });
    } else {
      await post(base + "/confirm", { step: lamp.id, revision: d.revision });
      detailNotice.value = t("ledger.noticeConfirmed", { label: lamp.label });
    }
    detail.value = await loadDetail(d.kind, d.order_id, undefined, true);
    detailHistory.value = [];
    if (scope.value !== "templates") void load();
  } catch (e) {
    const status = (e as { status?: number }).status;
    if (status === 409) {
      detailNotice.value = t("ledger.noticeConflict");
      try {
        detail.value = await loadDetail(d.kind, d.order_id, undefined, true);
      } catch {}
    } else {
      shareError.value = e instanceof Error ? e.message : t("work.operationFailed");
    }
  } finally {
    approveBusy.value = false;
  }
}

function toggleReturnBox() {
  returnOpen.value = !returnOpen.value;
  if (returnOpen.value) {
    returnStep.value =
      detailActionableLamp.value?.id ||
      returnableSteps.value[returnableSteps.value.length - 1]?.id ||
      "";
  }
}

async function submitReturnLamp() {
  const d = detail.value;
  const stepId = returnStep.value;
  if (!d || !stepId || approveBusy.value) return;
  approveBusy.value = true;
  shareError.value = "";
  detailNotice.value = "";
  try {
    const base = orderPath(d.kind, d.order_id);
    await post(base + `/steps/${encodeURIComponent(stepId)}/redo`, {
      reason: returnReason.value.trim() || t("ledger.returnDefaultReason"),
      revision: d.revision,
    });
    const lbl = detailStepLabels.value[stepId] || stepId;
    detailNotice.value = t("ledger.noticeReturned", { label: lbl });
    returnOpen.value = false;
    returnReason.value = "";
    detail.value = await loadDetail(d.kind, d.order_id, undefined, true);
    detailHistory.value = [];
    if (scope.value !== "templates") void load();
  } catch (e) {
    const status = (e as { status?: number }).status;
    if (status === 409) {
      detailNotice.value = t("ledger.noticeConflict");
      try {
        detail.value = await loadDetail(d.kind, d.order_id, undefined, true);
      } catch {}
    } else {
      shareError.value = e instanceof Error ? e.message : t("work.operationFailed");
    }
  } finally {
    approveBusy.value = false;
  }
}

async function bringToChatAsReference() {
  if (!detail.value || actionBusy.value) return;
  actionBusy.value = true;
  shareError.value = "";
  try {
    const d = detail.value;
    const s = await api.createSession(t("ledger.sessionReferenceTitle", { title: d.intent.slice(0, 28) }));
    const prompt = d.historical
      ? t("ledger.referencePromptRev", { intent: d.intent, kind: d.kind, orderId: d.order_id, rev: d.revision })
      : t("ledger.referencePrompt", { intent: d.intent, kind: d.kind, orderId: d.order_id });
    try {
      sessionStorage.setItem("pulla.handoff." + s.id, prompt);
    } catch {}
    await router.push("/chat/" + s.id);
  } catch (e) {
    shareError.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    actionBusy.value = false;
  }
}

async function continueAsNewOrder() {
  if (!detail.value || actionBusy.value) return;
  actionBusy.value = true;
  shareError.value = "";
  try {
    const d = detail.value;
    const template = catalog.value.find(item => item.kind === d.kind) || { kind: d.kind, title: d.title || d.kind };
    await router.push(openingLocation(template, d));
  } catch (e) {
    shareError.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    actionBusy.value = false;
  }
}

let version = 0;
async function load(directJump = false) {
  if (scope.value === "templates") return;
  const current = ++version;
  loading.value = true;
  try {
    const queryText = q.value.trim();
    const params = new URLSearchParams({
      scope: scope.value,
      kind: kind.value,
      domain: domain.value,
      status: status.value,
      tag: tag.value, q: queryText,
      offset: String(page.value * 20),
      limit: "20",
    });
    const res = await request<{ items: LedgerRow[]; more: boolean }>("/api/ledger?" + params);
    if (current === version) {
      items.value = res.items;
      more.value = res.more;
      error.value = "";
      if (directJump && UUID_RE.test(queryText)) {
        const hit = res.items.find((row) => row.order_id.toLowerCase() === queryText.toLowerCase());
        if (hit) void open(hit);
      }
    }
  } catch (e) {
    if (current === version) error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    if (current === version) loading.value = false;
  }
}

function clearFilters() {
  q.value = "";
  domain.value = "";
  kind.value = "";
  status.value = "";
  tag.value = "";
  feature.value = "";
  page.value = 0;
  void load();
}

watch([scope, kind, domain, status, tag], () => {
  if (scope.value !== "templates") previewItem.value = null;
  page.value = 0;
  if (route.query.order || route.query.tab !== scope.value) {
    void router.replace({ path: "/ledger", query: { tab: scope.value } });
  }
  if (scope.value !== "templates") void load();
});

let lastFocusRefresh = 0;
function onWindowFocus() {
  if (document.hidden) return;
  const nowTs = Date.now();
  if (nowTs - lastFocusRefresh < 3000) return;
  lastFocusRefresh = nowTs;
  if (detail.value && !detail.value.historical) {
    const selected = detail.value;
    void loadDetail(selected.kind, selected.order_id, undefined, !selected.goal_met)
      .then((fresh) => {
        if (detail.value !== selected) return;
        detail.value = fresh;
        if (detailTab.value === "process" && fresh.revision !== selected.revision) void loadProcess();
      })
      .catch(() => {});
  }
}

function onLedgerKeyDown(e: KeyboardEvent) {
  if (e.key === "Escape" && detail.value) {
    e.preventDefault();
    closeDetail();
  }
}

onMounted(async () => {
  window.addEventListener("focus", onWindowFocus);
  document.addEventListener("visibilitychange", onWindowFocus);
  window.addEventListener("keydown", onLedgerKeyDown);
  catalogLoading.value = true;
  try {
    await refreshCatalogue();
  } catch {
    catalog.value = [];
  } finally {
    catalogLoading.value = false;
  }
  if (scope.value !== "templates") await load();
  await nextTick();
  if (saved) root.value?.closest(".stage")?.scrollTo(0, saved.top);
});

onBeforeRouteLeave(() => {
  const ledgerPosition: LedgerPosition = {
    actor: getActor(), tab: scope.value, kind: kind.value, domain: domain.value, q: q.value,
    status: status.value, tplDomain: tplDomain.value, tplQuery: tplQuery.value,
    tag: tag.value, feature: feature.value, page: page.value, top: root.value?.closest(".stage")?.scrollTop ?? 0,
  };
  if (history.state?.current === route.fullPath) history.replaceState({ ...history.state, ledgerPosition }, "");
});

onUnmounted(() => {
  window.removeEventListener("focus", onWindowFocus);
  document.removeEventListener("visibilitychange", onWindowFocus);
  window.removeEventListener("keydown", onLedgerKeyDown);
});

const expandedProgress = ref("");
function progressOnly(row: LedgerRow) {
  return row.status !== "goal_met" && !row.can_write;
}

async function open(r: LedgerRow) {
  if (progressOnly(r)) {
    expandedProgress.value = expandedProgress.value === r.order_id ? "" : r.order_id;
    return;
  }
  error.value = "";
  try {
    // Completed orders open the verification & export modal directly; in-progress orders jump to the owner's session.
    if (r.status === "goal_met") {
      await router.push({
        path: "/ledger",
        query: { kind: r.kind, order: r.order_id },
      });
    } else if (r.origin_session_id && r.origin_session_alive) {
      await router.push({
        path: "/chat/" + r.origin_session_id,
        query: { workOrder: r.order_id, workKind: r.kind },
      });
    } else {
      const s = await api.createSession(r.intent);
      await api.bindWork(s.id, r.kind, r.order_id);
      await router.push({
        path: "/chat/" + s.id,
        query: { workOrder: r.order_id, workKind: r.kind },
      });
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  }
}

function primaryCtaLabel(r: LedgerRow): string {
  if (progressOnly(r)) return t(expandedProgress.value === r.order_id ? "ledger.hideProgress" : "ledger.viewProgress");
  if (r.status === "goal_met") return t("ledger.ctaReviewExport");
  if (r.origin_session_alive) return t("ledger.ctaContinue");
  return t("ledger.ctaContinueChat");
}

async function removeRow(r: LedgerRow) {
  error.value = "";
  try {
    await del(orderPath(r.kind, r.order_id));
    items.value = items.value.filter((item) => !(item.kind === r.kind && item.order_id === r.order_id));
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  }
}

function closeDetail() {
  detail.value = null;
  shareError.value = "";
  detailNotice.value = "";
  dialogueError.value = "";
  returnOpen.value = false;
  void router.replace({ path: "/ledger", query: { tab: scope.value } }).catch(() => {});
}
</script>

<template>
  <section ref="root" class="page ledger-page">
    <Onboarding />
    <div class="page-head">
      <div>
        <h1 class="title">{{ t("ledger.title") }}</h1>
      </div>
      <div class="segmented" role="tablist" :aria-label="t('ledger.viewAria')">
        <button
          type="button"
          class="seg-btn"
          :class="{ active: scope === 'templates' }"
          :aria-pressed="scope === 'templates'"
          @click="scope = 'templates'"
        >
          {{ t("ledger.tab.templates") }}
        </button>
        <button
          type="button"
          class="seg-btn"
          :class="{ active: scope === 'mine' }"
          :aria-pressed="scope === 'mine'"
          @click="scope = 'mine'"
        >
          {{ t("ledger.tab.mine") }}
        </button>
        <button
          type="button"
          class="seg-btn"
          :class="{ active: scope === 'enterprise' }"
          :aria-pressed="scope === 'enterprise'"
          @click="scope = 'enterprise'"
        >
          {{ t("ledger.tab.enterprise") }}
        </button>
      </div>
    </div>

    <p v-if="error" class="error">{{ error }}</p>
    <p v-if="shareError" class="error">{{ shareError }}</p>

    <div v-if="allTags.length && allTags.length <= 12" class="toolbar filter-tags" :aria-label="t('ledger.tagFilterAria')">
      <button class="btn compact" :aria-pressed="!tag" @click="tag = ''">{{ t("ledger.allTags") }}</button>
      <button v-for="item in allTags" :key="item" class="btn compact" :class="{ warm: tag === item }"
        :aria-pressed="tag === item" @click="tag = tag === item ? '' : item">{{ item }}</button>
    </div>
    <!-- View 1: Launch New Work Order from Published Templates -->
    <template v-if="scope === 'templates'">
      <div class="filter-bar">
        <input
          v-model="tplQuery"
          class="filter-search"
          type="search"
          :aria-label="t('ledger.searchTplAria')"
          :placeholder="t('ledger.searchTplPlaceholder')"
        />
        <select v-if="allTags.length" v-model="tag" class="filter-select" :class="{ 'narrow-tags': allTags.length <= 12 }" :aria-label="t('ledger.tagFilterAria')">
          <option value="">{{ t("ledger.allTags") }}</option>
          <option v-for="item in allTags" :key="item" :value="item">{{ item }}</option>
        </select>
        <select v-model="tplDomain" class="filter-select" :aria-label="t('ledger.domainFilterAria')">
          <option value="">{{ t("ledger.allDomains") }}</option>
          <option v-for="d in domains" :key="d" :value="d">{{ domainText(d) }}</option>
        </select>
        <select v-model="feature" class="filter-select feature-select" :aria-label="t('ledger.featureFilterAria')">
          <option value="">{{ t("ledger.allFeatures") }}</option>
          <option value="external">{{ t("work.legend.external") }}</option>
          <option value="confirm">{{ t("work.legend.confirm") }}</option>
          <option value="delivery">{{ t("work.legend.delivery") }}</option>
        </select>
        <button
          v-if="tplQuery || tplDomain || tag || feature"
          class="btn ghost"
          type="button"
          @click="
            tplQuery = '';
            tplDomain = '';
            tag = '';
            feature = '';
          "
        >
          {{ t("work.clear") }}
        </button>
      </div>

      <div v-if="catalogLoading && !catalog.length" class="card-block empty-card">{{ t("ledger.loadingTemplates") }}</div>
      <div v-else-if="!filteredCatalog.length" class="card-block empty-card">
        <strong>{{ catalog.length ? t("ledger.noMatchTemplates") : t("ledger.noPublishedTemplates") }}</strong>
        <p class="hint">
          {{
            catalog.length
              ? t("ledger.noMatchTemplatesHint")
              : t("ledger.noPublishedTemplatesHint")
          }}
        </p>
      </div>

      <div v-else>
        <div class="bead-legend" aria-hidden="true">
          <span><i class="legend-dot external" />{{ t("work.legend.external") }}</span>
          <span><i class="legend-dot confirm" />{{ t("work.legend.confirm") }}</span>
          <span><i class="legend-dot delivery" />{{ t("work.legend.delivery") }}</span>
        </div>
        <div class="lamp-card-grid">
        <article
          v-for="tpl in filteredCatalog"
          :key="tpl.kind"
          class="entity-card template-launch-card"
          @click="previewItem = tpl"
        >
          <header class="entity-head">
            <div class="entity-title-wrap">
              <h2 class="entity-title">{{ tpl.title }}</h2>
              <div v-if="visibleTemplateTags(tpl.domain, tpl.tags).length" class="entity-meta">
                <span v-for="tagItem in visibleTemplateTags(tpl.domain, tpl.tags).slice(0, 3)" :key="tagItem" class="pill">{{ tagItem }}</span>
                <small v-if="visibleTemplateTags(tpl.domain, tpl.tags).length > 3">+{{ visibleTemplateTags(tpl.domain, tpl.tags).length - 3 }}</small>
              </div>
            </div>
            <span v-if="tpl.connector_unverified" class="status-chip st-waiting"><i class="status-dot" />{{ t("ledger.connectorUnverified") }}</span>
          </header>
          <p v-if="tpl.trigger_hint" class="tpl-hint" :title="tpl.trigger_hint">{{ tpl.trigger_hint }}</p>
          <MiniLampStrip :lamps="tpl.lamps" />
          <div class="launch-structure">
            <span>{{ (tpl.lamps?.length || 0) === 1 ? t("ledger.stepCountSingle") : t("ledger.stepCount", { count: tpl.lamps?.length || 0 }) }}</span><span>{{ (tpl.route_count || 1) === 1 ? t("ledger.routeCountSingle") : t("ledger.routeCount", { count: tpl.route_count || 1 }) }}</span>
            <span v-if="tpl.lamps?.some(l => l.confirm || l.kind === 'action')">{{ t("ledger.hasHumanConfirm") }}</span>
            <span v-if="tpl.connector_names?.length">{{ t("ledger.connectedSystems", { names: tpl.connector_names.join(t("work.listSep")) }) }}</span>
          </div>
          <footer class="entity-foot">
            <span class="entity-foot-meta"><template v-if="tpl.version">v{{ tpl.version }} · </template>{{ domainText(tpl.domain) }}</span>
            <div class="entity-foot-actions" @click.stop>
              <button type="button" class="btn ghost compact" aria-haspopup="dialog" @click="previewItem = tpl">
                {{ t("ledger.viewTemplate") }}
              </button>
              <button
                type="button"
                class="btn primary compact"
                :disabled="launchingKind === tpl.kind"
                @click="startFromTemplate(tpl)"
              >
                {{ launchingKind === tpl.kind ? t("ledger.preparingSession") : t("ledger.startNow") }}
              </button>
            </div>
          </footer>
        </article>
        </div>
      </div>
      <TemplatePreview v-if="previewItem" :item="previewItem" :busy="!!launchingKind"
        @close="previewItem = null" @start="startFromTemplate(previewItem)" />
    </template>

    <!-- View 2/3/4: Pending-Me / Mine / Enterprise Archive -->
    <template v-else>
      <form
        class="filter-bar"
        @submit.prevent="
          page = 0;
          load(true);
        "
      >
        <input
          v-model="q"
          class="filter-search"
          type="search"
          :aria-label="t('ledger.keywordAria')"
          :placeholder="t('ledger.keywordPlaceholder')"
        />
        <select v-if="allTags.length" v-model="tag" class="filter-select" :class="{ 'narrow-tags': allTags.length <= 12 }" :aria-label="t('ledger.tagFilterAria')">
          <option value="">{{ t("ledger.allTags") }}</option>
          <option v-for="item in allTags" :key="item" :value="item">{{ item }}</option>
        </select>
        <select v-model="domain" class="filter-select" :aria-label="t('ledger.domainAria')">
          <option value="">{{ t("ledger.allDomains") }}</option>
          <option v-for="d in domains" :key="d" :value="d">{{ domainText(d) }}</option>
        </select>
        <select v-model="kind" class="filter-select" :aria-label="t('ledger.templateTypeAria')">
          <option value="">{{ t("ledger.allTemplates") }}</option>
          <option v-for="tplItem in catalog" :key="tplItem.kind" :value="tplItem.kind">{{ tplItem.title }}</option>
        </select>
        <select v-model="status" class="filter-select" :aria-label="t('ledger.orderStatusAria')">
          <option value="">{{ t("ledger.allStatuses") }}</option>
          <option v-for="(text, key) in statusFilterLabels" :key="key" :value="key">{{ text }}</option>
        </select>
        <button class="btn soft" type="submit">{{ t("ledger.searchBtn") }}</button>
        <button v-if="hasFilters" class="btn ghost" type="button" @click="clearFilters">{{ t("work.clear") }}</button>
      </form>

      <div v-if="loading && !items.length" class="card-block empty-card">{{ t("ledger.loadingOrders") }}</div>
      <div v-else-if="!items.length" class="card-block empty-card">
        <strong>
          {{
            hasFilters
              ? t("ledger.noMatchingOrders")
              : scope === "mine"
                ? t("ledger.noMyOrders")
                : t("ledger.noEnterpriseOrders")
          }}
        </strong>
        <p class="hint">
          {{
            hasFilters
              ? t("ledger.noMatchingOrdersHint")
              : t("ledger.emptyOrdersHint")
          }}
        </p>
        <div v-if="!hasFilters && scope !== 'enterprise'" style="margin-top: 10px">
          <button type="button" class="btn soft compact" @click="scope = 'templates'">{{ t("ledger.goSelectTemplate") }}</button>
        </div>
      </div>

      <div v-else class="lamp-card-grid">
        <article
          v-for="r in items"
          :key="r.kind + ':' + r.order_id"
          class="entity-card"
          :class="'card-st-' + cardBadge(r).cls"
          @click="open(r)"
        >
          <header class="entity-head">
            <div class="entity-title-wrap">
              <h2 class="entity-title" :title="r.subject || r.intent">{{ r.subject || r.intent }}</h2>
              <div class="entity-meta">
                <span>{{ r.title || r.kind }}</span>
                <span class="dot-sep">·</span>
                <span>{{ domainText(r.domain) }}</span>
                <span class="dot-sep">·</span>
                <span>{{ confirmationLabel(r) }}</span>
              </div>
            </div>
            <span class="status-chip" :class="'st-' + cardBadge(r).cls">
              <i class="status-dot" />{{ cardBadge(r).text }}
            </span>
          </header>
          <div class="toolbar" v-if="visibleTemplateTags(r.domain, r.tags).length"><span v-for="tagItem in visibleTemplateTags(r.domain, r.tags)" :key="tagItem" class="pill">{{ tagItem }}</span></div>

          <p v-if="r.result_summary" class="result-summary" :title="r.result_summary"><b v-if="r.result_conclusion">{{ t("work.track.conclusionLabel") }} · </b>{{ r.result_conclusion || r.result_summary }} <small v-if="r.result_conclusion && r.transport_summary">{{ r.transport_summary }}</small></p>
          <OutcomeNotes :outcome="r.outcome" />
          <div v-if="ledgerRowHasExternalAlert(r) && ((r.external_unadopted_count || 0) > 0 || (r.external_attempt_count || 0) > 0 || hasProtocolError(r.outcome))" class="card-external-alert" role="status">
            <span class="card-external-alert-head">
              <NavIcon name="alert" :size="12" />
              <strong>{{ r.external_unadopted_count ? t("work.stage.verify") : hasProtocolError(r.outcome) ? t("work.outcome.protocol_error") : t("work.track.externalExceptionTitle") }}</strong>
            </span>
            <small v-if="r.external_attempt_count">
              {{ t("work.stage.counts", { sent: r.external_attempt_count, received: r.external_receipt_count || 0, used: r.external_adopted_count || 0 }) }}
            </small>
          </div>
          <div v-if="r.continues_summary || r.continued_count" class="lineage-row">
            <span v-if="r.continues_summary" class="lineage-chip" :title="r.continues_summary">{{ t("ledger.continuesFrom", { summary: r.continues_summary }) }}</span>
            <span v-if="r.continued_count" class="lineage-chip">{{ t("ledger.continuedCount", { count: r.continued_count }) }}</span>
          </div>
          <div class="mini-rail-box" :aria-label="t('work.miniStrip.totalStepsAria', { count: r.total_count || 0 })">
            <div v-if="r.lamps?.length" class="mini-rail" :class="{ 'fit-compact': r.lamps.length <= 5 }">
              <template v-for="(lamp, idx) in r.lamps" :key="lamp.id">
                <span
                  v-if="idx > 0"
                  class="mini-wire"
                  :class="{ lit: ['done', 'skipped'].includes(lampState(r.lamps[idx - 1])) }"
                />
                <div class="mini-node" :class="'st-' + lampState(lamp)" :title="lamp.label">
                  <span class="mini-bead">
                    <template v-if="lampState(lamp) === 'done'">✓</template>
                    <template v-else-if="lampState(lamp) === 'skipped'">↷</template>
                    <template v-else>{{ idx + 1 }}</template>

                  </span>
                  <span class="mini-label">{{ lamp.label }}</span>
                </div>
              </template>
            </div>
            <span v-else class="muted" style="font-size: 12px">{{ t("ledger.noStepsYet") }}</span>
          </div>

          <details v-if="r.matches?.length" class="match-clues" @click.stop @keydown.stop>
            <summary>{{ t("ledger.hitCount", { count: r.matches.length }) }} · {{ r.matches[0]?.filename || r.matches[0]?.label }}</summary>
            <p v-for="(m, mi) in r.matches" :key="mi" class="match-clue">
              <strong>{{ t("ledger.matchHit", { name: m.filename || m.label }) }}</strong>{{ m.snippet }}
            </p>
          </details>

          <div v-if="progressOnly(r) && expandedProgress === r.order_id" class="result-summary">
            <strong>{{ t("ledger.ownerMeta", { name: r.owner }) }} · {{ r.order_id }}</strong>
            <p>{{ r.intent }}</p>
            <p v-for="(value, key) in r.opening_values" :key="key">{{ key }} · {{ value }}</p>
          </div>
          <footer class="entity-foot">
            <span class="entity-foot-meta" :title="r.updated ? formatTime(r.updated) : undefined">
              {{ progressText(r.done_count ?? r.lit_count ?? 0, r.skipped_count ?? 0, r.total_count ?? r.lamps?.length ?? 0) }}<template v-if="r.updated"> · {{ formatShortTime(r.updated) }}</template>
            </span>
            <div class="entity-foot-actions" @click.stop>
              <template v-if="r.can_write">
                <span
                  v-if="!r.can_delete"
                  class="muted"
                  style="font-size: 11.5px"
                  :title="t('ledger.pendingDeleteTitle')"
                >
                  {{ t("ledger.pendingShort") }}
                </span>
                <ConfirmButton
                  v-else
                  :label="t('work.delete')"
                  btn-class="link-btn danger"
                  :confirm-text="t('ledger.confirmDelete')"
                  :message="t('ledger.deleteConfirmMsg', { intent: r.intent })"
                  @confirm="removeRow(r)"
                />
              </template>
              <button
                type="button"
                class="btn compact"
                :class="r.status === 'goal_met' ? 'ghost' : 'soft'"
                @click="open(r)"
              >
                {{ primaryCtaLabel(r) }}
              </button>
            </div>
          </footer>
        </article>
      </div>

      <div v-if="page > 0 || more" class="pager-bar">
        <button
          class="btn ghost"
          type="button"
          :disabled="!page"
          @click="
            page--;
            load();
          "
        >
          {{ t("ledger.prevPage") }}
        </button>
        <span class="muted">{{ t("ledger.pageIndicator", { page: page + 1 }) }}</span>
        <button
          class="btn ghost"
          type="button"
          :disabled="!more"
          @click="
            page++;
            load();
          "
        >
          {{ t("ledger.nextPage") }}
        </button>
      </div>
    </template>

    <!-- One-Stop Verification & Approval Modal -->
    <div
      v-if="detail"
      class="modal-mask archive-mask"
      role="dialog"
      aria-modal="true"
      :aria-label="t('ledger.detailDialogAria')"
      @click.self="closeDetail"
      @keydown.escape="closeDetail"
    >
      <div class="modal-panel modal-wide archive-modal">
        <header class="modal-head">
          <button class="btn ghost icon-btn" type="button" :aria-label="t('work.close')" @click="closeDetail"><NavIcon name="close" :size="15" /></button>
          <div style="min-width: 0">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
              <WorkSubject compact :order="detail" :editable="!!detail.can_write && !detail.historical && route.query.resume_reason !== 'busy'"
                @renamed="detail = $event; load()" />
              <span v-if="detail.goal_met" class="pill" :class="{ published: delivered(detail.outcome), warn: hasProtocolError(detail.outcome) }">
                {{ t(hasProtocolError(detail.outcome) ? "work.track.bannerArchivedProtocolError" : delivered(detail.outcome) ? "ledger.badge.done" : "work.outcome.archived") }}
              </span>
              <span v-else-if="detail.frozen" class="pill pending">{{ t("ledger.badge.pending") }}</span>
              <span v-else-if="detailActionableLamp" class="pill pending">{{ t("ledger.badge.waiting") }}</span>
              <span v-else-if="detail.can_write" class="pill">{{ t("ledger.badge.todo") }}</span>
              <span v-else class="pill">{{ t("ledger.inProgressReadOnly") }}</span>
            </div>
            <p v-if="detail.result_summary" class="result-summary handoff-summary">{{ detail.result_conclusion || detail.result_summary }} <small v-if="detail.result_conclusion && detail.transport_summary">{{ detail.transport_summary }}</small></p>
            <div class="toolbar" v-if="detail.goal_met">
              <span class="tag" v-for="source in new Set(detail.steps.map(sourceLabel).filter(Boolean))" :key="source">{{ source }}</span>
            </div>
          </div>
          <div class="toolbar">
            <button
              class="btn soft compact"
              type="button" @click="downloadFile(exportPath(detail.kind, detail.order_id, detail.historical ? detail.revision : undefined), t('work.exportFilename', { id: detail.order_id.slice(0, 8) })).catch(e => shareError = e instanceof Error ? e.message : t('work.downloadFailed'))">{{ t("work.exportResult") }}</button>
            <button type="button" class="btn ghost compact" :aria-expanded="moreActions"
              @click="moreActions = !moreActions; archiveScroll?.scrollTo(0, 0)">
              {{ t("ledger.moreActions") }} {{ moreActions ? "▴" : "▾" }}
            </button>
          </div>
        </header>

        <nav class="archive-tabs" :aria-label="t('ledger.detailTabsAria')">
          <button
            type="button"
            class="tab-btn"
            :class="{ active: detailTab === 'content' }"
            @click="selectDetailTab('content')"
          >
            {{ t("ledger.tabContent") }}
          </button>
          <button
            type="button"
            class="tab-btn"
            :class="{ active: detailTab === 'history' }"
            @click="selectDetailTab('history')"
          >
            {{ t("ledger.tabHistory") }}
          </button>
          <button
            v-if="detail.goal_met && !detail.historical"
            type="button" class="tab-btn" :class="{ active: detailTab === 'process' }" @click="selectDetailTab('process')"
          >{{ t("ledger.process") }}</button>
          <button
            v-if="detail.has_dialogue"
            type="button"
            class="tab-btn"
            :class="{ active: detailTab === 'dialogue' }"
            @click="selectDetailTab('dialogue')"
          >
            {{ t("ledger.tabDialogue") }}
          </button>
        </nav>

        <div class="archive-scroll" ref="archiveScroll">
          <div class="toolbar archive-actions" v-if="moreActions">
            <button
              v-if="detail.goal_met"
              class="btn ghost compact"
              type="button"
              :disabled="actionBusy"
              @click="bringToChatAsReference"
            >
              {{ t("ledger.bringToChat") }}
            </button>
            <button
              v-if="detail.goal_met"
              class="btn ghost compact"
              type="button"
              :disabled="actionBusy"
              @click="continueAsNewOrder"
            >
              {{ t("ledger.continueAsNew") }}
            </button>
            <button v-if="detail.goal_met && detail.role === 'owner' && !detail.historical"
              class="btn soft compact" type="button" :aria-expanded="handoffOpen" @click="handoffOpen = !handoffOpen">
              {{ t("ledger.handoff") }}
            </button>
            <button class="btn ghost compact" type="button" @click="copyLink">
              {{ copied ? t("ledger.copied") : t("ledger.copyLink") }}
            </button>

          </div>
        <form v-if="handoffOpen && moreActions" class="handoff" @submit.prevent="handoff">
          <p class="hint">{{ t("ledger.handoffHint", { rev: detail.revision }) }}</p>
          <input v-model="recipient" required :disabled="sending" :placeholder="t('ledger.recipient')"
            :aria-label="t('ledger.recipient')" @input="handoffResult = ''" />
          <button type="submit" class="btn primary compact" :disabled="sending || !recipient.trim()">{{ t("ledger.notify") }}</button>
          <span role="status">{{ handoffResult }}</span>
        </form>

        <div v-if="detail.historical" class="historical-strip">
          <span>{{ t("ledger.viewingHistorical", { rev: detail.revision, currentRev: detail.current_revision ?? detail.revision }) }}</span>
          <button type="button" class="btn ghost compact" @click="jumpToRevision(undefined)">{{ t("ledger.backToLatest") }}</button>
        </div>

        <div v-if="detailNotice" class="detail-notice">{{ detailNotice }}</div>

        <!-- Approval controls share the content scroller so long previews never hide the steps. -->
        <p v-if="detailActionableLamp && detailTab === 'content' && !detail.frozen && route.query.resume_reason !== 'busy'" class="hint">
          {{ t(detail.visibility === 'private' ? 'work.opening.privateDialogue' : 'work.opening.sharedDialogue') }}
        </p>
        <section v-if="detailTab === 'content' && detail.can_approve && !detail.historical && !detail.goal_met && route.query.resume_reason !== 'busy'" class="approval-bar">
          <div class="approval-main">
            <div class="approval-info">
              <template v-if="detailActionableLamp">
                <strong v-if="detail.frozen?.step === detailActionableLamp.id">
                  {{ t("ledger.approvalFrozen", { label: detailActionableLamp.label }) }}
                </strong>
                <strong v-else-if="detail.preview?.step === detailActionableLamp.id">
                  {{ t("ledger.approvalExecute", { label: detailActionableLamp.label }) }}
                </strong>
                <strong v-else>
                  {{ t("ledger.approvalConfirm", { label: detailActionableLamp.label }) }}
                </strong>
                <p class="muted" style="margin: 2px 0 0; font-size: 12px">
                  {{ t("ledger.approvalHint") }}
                </p>
              </template>
              <template v-else>
                <strong>{{ t("ledger.approvalInProgress") }}</strong>
                <p class="muted" style="margin: 2px 0 0; font-size: 12px">
                  {{ t("ledger.approvalInProgressHint") }}
                </p>
              </template>
            </div>
            <div class="approval-actions">
              <button
                v-if="detailActionableLamp"
                type="button"
                class="btn primary compact"
                :disabled="approveBusy"
                @click="approveCurrentLamp"
              >
                {{
                  approveBusy
                    ? t("ledger.processing")
                    : detail.frozen?.step === detailActionableLamp.id
                      ? t("ledger.reconcileReceipt")
                      : detail.preview?.step === detailActionableLamp.id
                        ? t("work.track.confirmExecute")
                        : t("work.track.confirmComplete")
                }}
              </button>
              <button
                v-if="returnableSteps.length"
                type="button"
                class="btn ghost compact"
                :disabled="approveBusy"
                @click="toggleReturnBox"
              >
                {{ returnOpen ? t("ledger.hideReturn") : t("work.track.returnForEdit") }}
              </button>
            </div>
          </div>

          <div
            v-if="detail.preview && detailActionableLamp && detail.preview.step === detailActionableLamp.id"
            class="approval-preview-box"
          >
            <PriorExecutionNotice :prior="detail.preview.prior_executions" />
            <div class="approval-preview-title"><NavIcon name="lock" :size="13" /><span>{{ t("ledger.approvalPreviewTitle") }}</span></div>
            <ActionComparison :preview="detail.preview" />
          </div>

          <form v-if="returnOpen" class="return-form" @submit.prevent="submitReturnLamp">
            <select v-model="returnStep" :aria-label="t('ledger.returnStepAria')">
              <option v-for="s in returnableSteps" :key="s.id" :value="s.id">{{ t("ledger.returnToStep", { label: s.label }) }}</option>
            </select>
            <input
              v-model="returnReason"
              :placeholder="t('ledger.returnPlaceholder')"
            />
            <button type="submit" class="btn danger compact" :disabled="approveBusy || !returnStep">{{ t("ledger.confirmReturn") }}</button>
          </form>
        </section>

        <div class="modal-body archive-body">
          <ArchiveUpdates v-if="detailTab === 'content' && detail.post_archive_updates" :order="detail" :key="detail.order_id + detail.post_archive_updates.latest_at" />
          <section v-if="detailTab === 'content'" class="archive-info">
            <strong v-if="detail.last_confirmed_at">{{ t("ledger.confirmedAt", { time: formatTime(detail.last_confirmed_at) }) }}</strong>
            <p v-if="detail.subject && detail.subject !== detail.intent" class="archive-intent">{{ t("work.subject.openingIntent", { intent: detail.intent }) }}</p>
            <p class="muted" style="margin: 4px 0 0; font-size: 12.5px">
              {{ t("ledger.detailMeta", { title: detail.title, version: detail.template_version, rev: detail.revision }) }}
              <template v-if="detail.owner">{{ t("ledger.detailOwner", { owner: actorLabel(detail.owner) }) }}</template>
            </p>
            <OutcomeNotes :outcome="detail.outcome" />
            <div v-if="detail.continues || detail.continued_by?.length" class="lineage-row">
              <button
                v-if="detail.continues"
                type="button"
                class="lineage-chip"
                @click="openRelated(detail.continues.kind, detail.continues.order_id)"
              >
                {{ t("ledger.continuesFrom", { summary: detail.continues.subject || detail.continues.intent || detail.continues.order_id.slice(0, 8) }) }}
              </button>
              <button
                v-for="child in detail.continued_by || []"
                :key="child.order_id"
                type="button"
                class="lineage-chip"
                @click="openRelated(child.kind, child.order_id)"
              >
                {{ t("ledger.continuedBy", { target: child.subject || child.intent || child.order_id.slice(0, 8) }) }}
              </button>
            </div>
          </section>
          <!-- Tab 1: Delivery Content -->
          <template v-if="detailTab === 'content'">
            <section v-if="detail.closed_steps?.length || detail.unresolved_receipts?.length" class="archive-step">
              <p v-if="detail.closed_steps?.length">
                <strong>{{ t("work.outcome.removed") }}</strong>
                {{ detail.closed_steps.map(s => s.label).join(t("work.listSep")) }}
              </p>
              <ReceiptPanel v-for="s in detail.closed_steps" :key="s.id" :step="s"
                :root="orderPath(detail.kind, detail.order_id)" :revision="detail.historical ? detail.revision : undefined" />
              <div v-for="r in detail.unresolved_receipts" :key="r.request" class="result-summary">
                {{ t("work.track.unresolvedItem", { step: detailStepLabels[r.step] || r.step }) }}
                <code>{{ r.request }}</code>
                <span class="tag">{{ t(`work.outcome.receipt.${r.status}`) }}</span>
                <span v-if="r.provenance === 'manual_verified'" class="tag">{{ t("work.track.provenanceManual") }}</span>
                <EvidenceTime :item="r" />
                <StepVerificationCard :verification="r.verification" />
                <ArtifactPreview v-for="f in (r.receipt_id ? [] : r.files)" :key="f.sha256 + f.filename"
                  :root="orderPath(detail.kind, detail.order_id)" :file="f"
                  :revision="detail.historical ? detail.revision : undefined" />
              </div>
            </section>
            <article
              v-for="(s, idx) in detail.steps"
              :key="s.id"
              class="archive-step"
              :class="{
                skipped: s.state === 'skipped',
                waiting: s.waiting_confirm || detail.preview?.step === s.id,
              }"
            >
              <!-- Clean 3-layer Done Step aligned with LampTrack (Originals first + Quiet Endorsement + Single Audit Drawer) -->
              <template v-if="isCleanDoneLedgerStep(s, detail)">
                <div class="archive-step-head">
                  <span class="archive-bead" :class="s.is_fallback ? 'fallback' : 'done'">✓</span>
                  <strong>{{ idx + 1 }}. {{ s.label }}</strong>
                  <span v-if="stepBusinessRef(s)" class="ref-pill">{{ t("work.track.receiptRefPrefix") }} {{ stepBusinessRef(s) }}</span>
                  <span class="muted archive-step-status" :class="{ fallback: s.is_fallback }">
                    {{ s.is_fallback ? t("ledger.stepBadge.fallback") : t("ledger.stepBadge.done") }}
                  </span>
                </div>

                <div class="ledger-clean-body">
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
                    <div v-if="s.kind === 'delivery' && s.evidence?.provisional === true" class="done-risk-callout tone-warn" role="note">
                      <NavIcon name="alert" :size="13" />
                      <div>
                        <strong>{{ t("work.provisional") }}</strong><template v-if="s.evidence.provisional_note"> · {{ s.evidence.provisional_note }}</template>
                      </div>
                    </div>
                  </template>

                  <div v-if="ledgerStepSummaryText(s)" class="archive-summary archive-summary-clean">
                    <MarkdownText :source="ledgerStepSummaryText(s)" />
                  </div>

                  <div v-if="s.files?.length" class="archive-files">
                    <ArtifactPreview
                      v-for="f in s.files"
                      :key="f.sha256 + f.filename"
                      :root="orderPath(detail.kind, detail.order_id)"
                      :file="f"
                      :revision="detail.historical ? detail.revision : undefined"
                    />
                  </div>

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
                        :aria-expanded="Boolean(detailAuditOpen[s.id])"
                        @click="detailAuditOpen[s.id] = !detailAuditOpen[s.id]"
                      >
                        <span>{{ s.receipts?.length || s.verification?.source === 'external_api' ? t("work.track.auditAndReceipts") : t("work.track.auditRecord") }}</span>
                        <NavIcon name="chevron-right" :size="13" class="audit-chevron" :class="{ open: detailAuditOpen[s.id] }" />
                      </button>
                    </div>

                    <div v-if="detailAuditOpen[s.id]" class="audit-drawer">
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
                        :root="orderPath(detail.kind, detail.order_id)"
                        :revision="detail.historical ? detail.revision : undefined"
                      />
                    </div>
                  </div>
                </div>
              </template>

              <!-- Non-done / Sub-order / Frozen Steps -->
              <template v-else>
                <div class="archive-step-head">
                  <span class="archive-bead" :class="stepStateBadge(s, detail).cls">
                    <template v-if="s.state === 'skipped'">↷</template>
                    <template v-else-if="s.state === 'done'">✓</template>
                    <template v-else>{{ idx + 1 }}</template>
                  </span>
                  <strong>{{ idx + 1 }}. {{ s.label }}</strong>
                  <span v-if="s.kind === 'sub_order'" class="tag icon-tag"><NavIcon name="layers" :size="11" />{{ t("work.sub.kind") }}</span>
                  <span v-else-if="s.kind !== 'delivery'" class="tag icon-tag"><NavIcon name="lock" :size="11" />{{ s.kind === "action" ? t("ledger.tagAction") : t("ledger.tagCapture") }}</span>
                  <span v-if="s.is_fallback && s.state !== 'done'" class="tag fallback-tag">{{ t("ledger.stepBadge.fallback") }}</span>
                  <span class="muted archive-step-status" :class="{ fallback: s.state === 'done' && s.is_fallback }">
                    {{ stepStateBadge(s, detail).text }}
                  </span>
                </div>

                <EvidenceTime :item="s" />
                <StepVerificationCard :verification="s.verification" />
                <div v-if="s.summary" class="archive-summary archive-summary-clean">
                  <MarkdownText :source="String(s.summary)" />
                </div>

                <p
                  v-if="!s.summary && !s.files?.length && s.state !== 'done' && s.state !== 'skipped'"
                  class="muted"
                  style="margin: 8px 0 0; font-size: 12.5px"
                >
                  {{ localizeStepMissing(s, detail.steps) || s.description || t("ledger.stepNotSubmitted") }}
                </p>

                <SubOrderTree v-if="s.sub_order" :child="s.sub_order" />
                <ReceiptPanel :step="s" :root="orderPath(detail.kind, detail.order_id)"
                  :revision="detail.historical ? detail.revision : undefined" />
                <p v-if="s.receipt_summary && !s.summary && !isHollowReceiptSummary(s, s.receipt_summary)" class="archive-summary">{{ s.receipt_summary }}</p>
                <div v-if="s.files?.length" class="archive-files">
                  <ArtifactPreview
                    v-for="f in s.files"
                    :key="f.sha256 + f.filename"
                    :root="orderPath(detail.kind, detail.order_id)"
                    :file="f"
                    :revision="detail.historical ? detail.revision : undefined"
                  />
                </div>
              </template>
            </article>
          </template>

          <!-- Tab 2: Historical Revisions -->
          <template v-else-if="detailTab === 'history'">
            <p v-if="historyLoading" class="muted">{{ t("ledger.loadingHistory") }}</p>
            <p v-else-if="!detailHistory.length" class="muted">{{ t("ledger.noHistory") }}</p>
            <template v-else>
              <p class="muted history-folded-note">{{ t("work.track.historyInternalFolded") }}</p>
              <article v-for="h in detailHistory.filter(isBusinessHistory)" :key="h.revision + ':' + h.at" class="business-history-row">
                <time class="muted" :title="formatTimeWithZone(h.at)">{{ formatTime(h.at) }}</time>
                <span class="history-description">{{ actorLabel(h.by || h.to) }} · {{ historyActionLabel(h, detailStepLabels) }}<template v-if="h.stage && !historyIncludesStage(h)"> · {{ detailStepLabels[h.stage] || h.stage }}</template></span>
                <button type="button" class="btn ghost compact" @click="jumpToRevision(h.revision)">{{ t("work.track.viewRevision", { rev: h.revision }) }}</button>
              </article>
            </template>
          </template>

          <template v-else-if="detailTab === 'process'">
            <p v-if="process?.dialogue === 'unavailable'" class="muted">{{ t("ledger.noSource") }}</p>
            <p v-if="process?.tool_records === 'unavailable'" class="muted">{{ t("ledger.noTrace") }}</p>
            <article v-for="(m, i) in process?.items" :key="i" class="dialogue-msg" :class="m.role">
              <div class="dialogue-role">
                <strong v-if="m.role === 'event'">{{ historyActionLabel(m, detailStepLabels) }}</strong>
                <strong v-else-if="m.role === 'tool'">{{ t("ledger.toolSummary") }} · {{ toolTitle(m.name) }}</strong>
                <strong v-else-if="m.role === 'receipt'">{{ m.handler }} · {{ m.receipt_id }}</strong>
                <strong v-else>{{ m.name || t(m.role === "user" ? "ledger.dialogueUser" : "ledger.dialogueAssistant") }}</strong>
                <span class="muted">{{ m.step ? detailStepLabels[m.step] || m.step : "" }} {{ m.revision != null ? "#" + m.revision : "" }} {{ m.created_at ? formatTime(m.created_at) : "" }}</span>
              </div>
              <div v-if="m.text" class="dialogue-text"><p>{{ m.text }}</p></div>
              <details v-if="['receipt', 'tool', 'event', 'requirement'].includes(m.role)">
                <summary>{{ t("ledger.record") }}</summary><pre class="record-json">{{ JSON.stringify(m, null, 2) }}</pre>
              </details>
            </article>
            <p v-if="dialogueError" class="error">{{ dialogueError }}</p>
            <p v-if="dialogueLoading" class="muted">{{ t("ledger.loadingDialogue") }}</p>
            <button v-else-if="process?.next_offset != null" class="btn" @click="loadProcess(process.next_offset)">{{ t("ledger.moreRecords") }}</button>
          </template>
          <!-- Source dialogue -->
          <template v-else-if="detailTab === 'dialogue'">
            <p v-if="dialogueLoading" class="muted">{{ t("ledger.loadingDialogue") }}</p>
            <p v-else-if="dialogueError" class="error">{{ dialogueError }}</p>
            <template v-else-if="dialogue">
              <div class="dialogue-head">
                <span class="tag">{{ t("ledger.dialogueTag") }}</span>
                <span class="muted" style="font-size: 12px">
                  {{ dialogue.title }}{{ dialogue.archived ? t("ledger.dialogueArchivedNote") : "" }}
                </span>
              </div>
              <p class="muted">{{ t(dialogue.archived ? "ledger.dialogueSnapshot" : "ledger.dialogueLive") }}</p>
              <p v-if="!dialogue.items.length" class="muted">{{ t("ledger.dialogueEmpty") }}</p>
              <article
                v-for="(m, mi) in dialogue.items"
                :key="m.seq ?? mi"
                class="dialogue-msg"
                :class="m.role"
              >
                <div class="dialogue-role">
                  <strong>{{ m.role === "user" ? t("ledger.dialogueUser") : t("ledger.dialogueAssistant") }}</strong>
                  <span v-if="m.created_at" class="muted">{{ formatTime(m.created_at) }}</span>
                </div>
                <div class="dialogue-text">
                  <MarkdownText v-if="m.role === 'assistant'" :source="m.text" />
                  <p v-else>{{ m.text }}</p>
                </div>
              </article>
            </template>
          </template>
        </div>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.stage-source { display:flex; flex-wrap:wrap; gap:6px 14px; margin:0; font-size:12px; }
.bead-legend {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 14px;
  margin: 0 0 10px;
  font-size: 11.5px;
  color: var(--muted);
}
.bead-legend > span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.legend-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  display: inline-block;
  box-sizing: border-box;
}
.legend-dot.external { background: #2b2621; border: 1.5px solid #2b2621; }
.legend-dot.confirm { background: #fff; border: 1.5px solid #b86c0e; }
.legend-dot.delivery { background: #faf7f2; border: 1.5px solid #d5ba94; }
.history-folded-note { margin: 0 0 8px; font-size: 12px; }
.handoff { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 14px 18px; border-bottom: 1px solid var(--line); font-size: 13px; }
.handoff p { flex-basis: 100%; margin: 0; }
.handoff input { width: min(100%, 240px); }
.tpl-files, .result-summary { margin: 0 0 14px; font-size: 13px; line-height: 1.65; overflow-wrap: anywhere; }
.result-summary { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.record-json { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; }
.dialogue-msg { overflow-wrap: anywhere; }
.dialogue-role { flex-wrap: wrap; }
.route-labels { display: flex; flex-wrap: wrap; gap: 6px; min-height: 22px; }

.seg-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  margin-left: 5px;
  border-radius: 5px;
  background: #c96b26;
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  line-height: 1;
}
.seg-btn.active .seg-count {
  background: #8a4b12;
}
.pending-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 11px 16px;
  margin-bottom: 16px;
  border-radius: 12px;
  background: #fdf4e4;
  border: 1px solid #e7c894;
  color: #7c4410;
  font-size: 13px;
}
.filter-bar {
  display: flex;
  flex-wrap: nowrap;
  gap: 8px;
  align-items: center;
  padding: 0;
  margin-bottom: 16px;
  background: transparent;
  border: 0;
  border-radius: 0;
}
.filter-search {
  flex: 1 1 200px;
  min-width: 140px;
}
.filter-select {
  width: auto;
  flex: 0 1 auto;
  min-width: 0;
  max-width: 180px;
}
@media (max-width: 960px) {
  .filter-bar {
    flex-wrap: wrap;
  }
  .filter-search {
    flex: 1 1 100%;
  }
  .filter-select {
    flex: 1 1 120px;
    max-width: none;
  }
}
.template-launch-card { cursor: pointer; }
.template-launch-card .entity-head { align-items: start; }
.template-launch-card .lamp-rail-shell { margin-top: auto; }
.tpl-hint {
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  margin: 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--muted);
}
.template-launch-card:hover {
  border-color: #d6b68d;
}
.reviewer-tag {
  color: #9a5212;
  font-weight: 500;
}
.review-note-strip {
  margin: 0;
  padding: 6px 10px;
  border-radius: 8px;
  background: #fbf3e6;
  border: 1px solid #ebd7b6;
  color: #7b4814;
  font-size: 12px;
  line-height: 1.45;
}
.match-clues {
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: 10px;
  background: #fbf6ee;
  border: 1px dashed #e3d2b8;
  min-width: 0;
}
.match-clues summary {
  cursor: pointer;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  font-size: 12.5px;
  color: var(--brand);
}
.match-clue {
  margin: 6px 0 0;
  font-size: 12px;
  line-height: 1.45;
  color: var(--ink-soft, #3b3630);
  word-break: break-word;
}
.match-clue strong {
  color: var(--brand, #8a4b12);
}
.entity-foot-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.pager-bar {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 14px;
  margin-top: 20px;
}
.detail-review-note {
  margin: 6px 0 0;
  font-size: 12.5px;
  color: #7b4814;
}
.detail-notice {
  padding: 9px 18px;
  background: #edf6ee;
  border-bottom: 1px solid #cde3cf;
  color: #246134;
  font-size: 12.5px;
  font-weight: 500;
}
.approval-bar {
  padding: 12px 18px;
  background: #fdf6e9;
  border-bottom: 1px solid #e7d0a6;
  display: grid;
  gap: 10px;
}
.approval-main {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.approval-info strong {
  font-size: 13.5px;
  color: #76400e;
}
.approval-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.approval-preview-box {
  padding: 10px 12px;
  border-radius: 10px;
  background: #fff;
  border: 1px solid #e7d4b3;
}
.approval-preview-title {
  font-size: 12px;
  font-weight: 600;
  color: #8a4b12;
}
.return-form {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.return-form select {
  width: auto;
  min-width: 170px;
}
.return-form input {
  flex: 1 1 220px;
}
.lineage-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}
.lineage-chip {
  border: 0;
  cursor: pointer;
  font-size: 12px;
  color: var(--brand, #8a4b12);
  background: var(--brand-soft, #f4e6d3);
  padding: 2px 8px;
  border-radius: 5px;
}
.lineage-chip:hover {
  text-decoration: underline;
}
.historical-strip {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 18px;
  background: #fdf4dc;
  border-bottom: 1px solid #e4c986;
  color: #7c510a;
  font-size: 12.5px;
}
.archive-tabs {
  display: flex;
  gap: 18px;
  padding: 0 18px;
  border-bottom: 1px solid var(--line);
  background: #fff;
}
.tab-btn {
  border: 0;
  background: transparent;
  padding: 10px 2px;
  font-size: 13px;
  color: var(--muted);
  border-bottom: 2px solid transparent;
  cursor: pointer;
}
.tab-btn.active {
  color: var(--brand, #8a4b12);
  border-bottom-color: var(--brand, #8a4b12);
  font-weight: 600;
}
.archive-body {
  display: grid;
  gap: 12px;
}
.archive-step {
  padding: 12px 16px;
  border-radius: 10px;
  background: var(--surface-soft, #faf7f2);
  border: 1px solid var(--line);
}
.archive-step.waiting {
  background: #fffaf0;
  border-color: #e4be82;
}
.archive-step.skipped {
  border-style: dashed;
  opacity: 0.85;
}
.archive-step-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.archive-bead {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  font-size: 12px;
  font-weight: 600;
  flex-shrink: 0;
}
.archive-bead.done {
  background: var(--good);
  color: #fff;
}
.archive-bead.waiting {
  background: #d9821f;
  color: #fff;
}
.archive-bead.pending {
  background: #3572a5;
  color: #fff;
}
.archive-bead.todo {
  background: var(--ink);
  color: #fff;
}
.archive-bead.grey {
  background: #e6dfd4;
  color: var(--muted);
}
.archive-bead.skipped {
  border: 1.5px dashed #aca497;
  color: var(--muted);
}
.archive-summary {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #fff;
  border: 1px solid #ede6da;
}
.fact-list {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 5px 12px;
  margin: 10px 0 0;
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
.archive-files {
  margin-top: 8px;
}
.raw-details {
  margin-top: 10px;
  font-size: 12px;
  color: var(--muted);
}
.raw-details summary {
  cursor: pointer;
}
.raw-details pre {
  margin: 8px 0 0;
  padding: 10px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid var(--line);
  max-height: 220px;
  overflow: auto;
  font: 12px/1.5 ui-monospace, monospace;
  color: var(--ink);
}
.dialogue-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.dialogue-msg {
  padding: 12px 14px;
  border-radius: 12px;
  border: 1px solid var(--line);
  background: #fff;
}
.dialogue-msg.user {
  background: #fbf6ee;
  border-color: #e7d7bf;
}
.dialogue-role {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  margin-bottom: 6px;
}
.dialogue-text p {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 13px;
  line-height: 1.55;
}
.tab-locked-hint {
  margin-left: auto;
  font-size: 12px;
  color: var(--muted);
  align-self: center;
  padding: 4px 8px;
}
.auth-status-card {
  padding: 11px 14px;
  border-radius: 12px;
  background: #fbf7ef;
  border: 1px solid #e6d7be;
  display: grid;
  gap: 6px;
}
.auth-status-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 12.5px;
}
.auth-status-pill {
  padding: 2px 8px;
  border-radius: 5px;
  font-weight: 600;
  font-size: 12px;
}
.auth-status-pill.done {
  background: #e6f2e8;
  color: #1f5c31;
}
.archive-step-status {
  margin-left: auto;
  font-size: 12px;
}
.archive-step-status.fallback {
  padding: 2px 8px;
  border-radius: 5px;
  border: 1px solid #efd6aa;
  font-weight: 500;
}
.archive-step-status.fallback,
.archive-bead.fallback,
.tag.fallback-tag {
  background: #fbf1df;
  color: #8a4b12;
}
.tag.fallback-tag {
  border-color: #efd6aa;
  font-weight: 500;
}
.auth-status-pill.pending {
  background: #fdebd3;
  color: #8a4b12;
}
.auth-status-pill.active {
  background: #efe9de;
  color: var(--ink);
}
.auth-meta-item {
  color: var(--ink);
  font-size: 12.5px;
}
.auth-evidence-note {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.45;
}
.entity-card, .entity-title-wrap, .mini-rail-box { min-width: 0; max-width: 100%; }
.ledger-page { min-width: 0; }
.lamp-card-grid { grid-template-columns: repeat(auto-fill, minmax(min(100%, 430px), 1fr)); }
.entity-title { overflow-wrap: anywhere; text-wrap: balance; }
.entity-foot { flex-wrap: nowrap; gap: 12px; }
.entity-foot-meta { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.entity-foot-actions { flex-shrink: 0; }
.template-launch-card .entity-title { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.launch-structure { display: flex; flex-wrap: wrap; gap: 4px 12px; color: var(--muted); font-size: 12px; margin: 12px 0; }
.template-launch-card .entity-foot { margin-top: 0; }
@media(max-height: 500px) {
  .archive-mask .archive-modal .modal-head { padding-block: 6px; gap: 4px; }
  .archive-mask .archive-modal .modal-head :deep(.compact h3) { -webkit-line-clamp: 1; }
  .archive-mask .tab-btn { padding-block: 6px; }
}
.archive-modal .modal-head { position: relative; display: flex; align-items: flex-start; padding: 14px 52px 12px 18px; }
.archive-modal .modal-head > div:first-of-type { flex: 1; }
.archive-modal .modal-head .toolbar { margin: 0; flex-shrink: 0; }
.archive-modal { max-height: 92dvh; min-width: 0; }
.archive-scroll { flex: 1 1 auto; min-height: 0; overflow-y: auto; overscroll-behavior: contain; overflow-wrap: anywhere; }
.archive-actions { margin: 0; padding: 10px 14px; background: var(--surface-soft); border-bottom: 1px solid var(--line); }
.archive-modal .archive-body { overflow: visible; grid-template-columns: minmax(0,1fr); padding-top: 12px; }
.archive-body > *, .archive-files, .archive-files > *, .archive-info, .handoff input { min-width: 0; max-width: 100%; }
.archive-info strong { font-size: 13px; color: var(--muted); }
.handoff-summary { white-space: normal; margin: 6px 0; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; }
.archive-info .result-summary, .archive-intent { white-space: normal; margin: 6px 0 0; font-size: 13px; }
.archive-tabs { flex: none; flex-wrap: wrap; }
.filter-tags { gap: 6px; flex-wrap: wrap; margin-bottom: 10px; }
.filter-tags button { max-width: 100%; white-space: normal; overflow-wrap: anywhere; }
.filter-tags button[aria-pressed="true"] {
  background: var(--ink);
  border-color: var(--ink);
  color: #fff;
}
.filter-tags button[aria-pressed="true"]:hover {
  background: #2f2a24;
  border-color: #2f2a24;
  color: #fff;
}
@media(min-width: 1121px) { .filter-select.narrow-tags { display: none; } }
@media(max-width: 1120px) { .filter-tags { display: none; } }
@media(max-width: 650px) {
  .filter-tags { display: none; }
  .ledger-page .filter-bar { padding: 0; margin-block: 12px; }
  .ledger-page .filter-bar .filter-select { flex: 1 1 38%; max-width: 100%; }
  .archive-mask { padding: 6px; }
  .archive-modal { max-height: calc(100dvh - 16px); }
  .archive-modal .modal-head { flex-direction: column; align-items: stretch; padding: 12px 46px 8px 12px; gap: 6px; }
  .archive-modal .modal-head .toolbar { flex-wrap: wrap; gap: 6px; }
  .archive-actions { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 6px; }
  .archive-actions .btn { white-space: normal; }
  .archive-modal .modal-head :deep(.compact h3) { -webkit-line-clamp: 3; }
  .archive-modal .modal-head > div:first-of-type { flex: none; }
  .archive-tabs { gap: 12px; padding: 0 12px; }
  .archive-body { padding: 10px; }
  .archive-step { padding: 10px; min-width: 0; }
  .archive-step-head { gap: 6px; }
  .ledger-page { padding: 14px 12px 24px; }
  .ledger-page .page-head { flex-wrap: wrap; gap: 8px; margin-bottom: 0; }
  .ledger-page form.filter-bar { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)) auto; }
  form.filter-bar .filter-search { grid-column: 1 / 3; grid-row: 1; }
  form.filter-bar button[type="submit"] { grid-column: 3; grid-row: 1; }
  form.filter-bar .filter-select { width: 100%; }
  form.filter-bar .filter-select:nth-of-type(odd) { grid-column: 1; }
  form.filter-bar .filter-select:nth-of-type(even) { grid-column: 2; }
  form.filter-bar .btn.ghost { grid-column: 3; grid-row: 2; }
  .entity-foot, .entity-foot-actions { flex-wrap: wrap; }
  .segmented { display: flex; max-width: 100%; flex-wrap: wrap; }
}
.icon-tag { display: inline-flex; align-items: center; gap: 4px; }
.card-external-alert {
  display: grid;
  gap: 2px;
  padding: 6px 10px;
  border-radius: 7px;
  background: #fbf3e7;
  border: 1px solid #e6cfa9;
  color: #7c4410;
  font-size: 12px;
}
.card-external-alert-head {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: #8a4b12;
}
.card-external-alert small {
  font-size: 11.5px;
  color: #7c4410;
}
.ref-pill {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 4px;
  background: #e6f3eb;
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
.ledger-clean-body {
  margin-top: 10px;
  display: grid;
  gap: 8px;
}
.ledger-clean-body .archive-files {
  margin-top: 0;
  display: grid;
  gap: 6px;
}
.ledger-clean-body .archive-files :deep(.artifact-card) {
  margin-top: 0;
}
.archive-summary-clean {
  margin-top: 0;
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
  color: #256c42;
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
.audit-drawer :deep(.evidence-times),
.audit-drawer :deep(.verify-card) {
  margin: 0;
}
.audit-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  color: var(--ink);
  line-height: 1.5;
}
.audit-meta-label {
  color: var(--muted);
}
.archive-modal .modal-head > .icon-btn { position: absolute; inset: 10px 10px auto auto; }
@media (max-width: 650px) { .filter-select { max-width: 100%; } .filter-search { flex-basis: 100%; } }
</style>
