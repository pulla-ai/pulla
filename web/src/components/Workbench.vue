<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { RouterLink, useRoute, useRouter } from "vue-router";
import { api, type ChatSessionDetail, type WorkSummary } from "../api";
import { t } from "../i18n";
import { post, designSession, openingLocation, type CatalogueItem, type OpeningInput, type Order } from "../workApi";
import BrowserPane from "./BrowserPane.vue";
import SessionPane from "./SessionPane.vue";
import NavIcon from "./NavIcon.vue";
import LampTrack from "./work/LampTrack.vue";
import OpeningCard from "./work/OpeningCard.vue";

const router = useRouter();
const route = useRoute();
const props = defineProps<{ sessionId: string }>();
const emit = defineEmits<{ deleted: []; created: [id: string]; changed: []; panelOpen: [open: boolean] }>();

const pane = ref<InstanceType<typeof SessionPane>>();
const form = ref<InstanceType<typeof OpeningCard>>();
async function saveOpeningEdits() { await form.value?.saveEdits(); }
const session = ref<ChatSessionDetail | null>(null);
const active = ref("");
const wide = ref(false);
const panelWidth = ref(Number(localStorage.getItem("pulla.workbench.width")) || 0);
const browserSeen = ref(false);
const workSeen = ref(false);
const admin = ref(false);
const modelConfigured = ref(false);
const hasModel = computed(() => (session.value ? session.value.model_configured !== false : modelConfigured.value));
const opening = ref(false);
const preselectedTemplate = ref("");
const launchKind = computed(() => !props.sessionId && typeof route.query.template === "string" ? route.query.template : "");
const launchKey = computed(() => launchKind.value ? JSON.stringify([launchKind.value, route.query.continues, route.query.continues_kind]) : "");
const draft = ref<OpeningInput>();
const launchMeta = ref<Pick<CatalogueItem, "kind" | "title" | "opening_fields">>();

function setDraft(input: OpeningInput) {
  draft.value = input;
}
async function createOpeningSession() {
  const input = draft.value;
  if (!input || !launchKind.value) throw new Error(t("work.opening.templateLabel"));
  const title = launchMeta.value?.kind === input.kind ? launchMeta.value.title : input.kind;
  return (await api.createSession(t("work.workbench.sessionHandleTitle", { title }), true, input)).id;
}
async function ensureFormSession() {
  if (props.sessionId) return props.sessionId;
  if (!pane.value) throw new Error(t("chat.createSessionFailed"));
  const sid = await pane.value.ensureDraftSession();
  await pane.value.uploadPending(sid);
  return sid;
}
const error = ref("");
const works = ref<WorkSummary[]>([]);
const drafts = ref<{ id: string; title: string }[]>([]);
const chooseDraft = ref("");
const handoff = ref(false);
const focusNotice = ref("");
let focusNoticeTimer: ReturnType<typeof setTimeout>;
function showFocusNotice(order?: Order) {
  if (!order?.popped_from_sub_order) return;
  focusNotice.value = t("work.sub.popped", { subject: order.subject || order.intent });
  clearTimeout(focusNoticeTimer);
  focusNoticeTimer = setTimeout(() => { focusNotice.value = ""; }, 6000);
}

const viewingDraft = computed(() => session.value?.work_card?.type === "opening");
const work = computed(() => viewingDraft.value ? undefined : session.value?.work as Order | undefined);
const queue = computed(() => session.value?.work_queue || []);
const selectedId = computed(() => viewingDraft.value ? session.value?.work_card?.id :
  queue.value.find(c => c.order_id === session.value?.work_id)?.id);
const nextDraft = computed(() => {
  const current = queue.value.findIndex(c => c.id === selectedId.value);
  return queue.value.slice(current + 1).find(c => !c.order_id)
    ?? queue.value.slice(0, Math.max(current, 0)).find(c => !c.order_id);
});
const pendingSuggestion = computed(() => {
  const card = session.value?.work_suggestion;
  return card && !card.result && card.order_id === work.value?.order_id ? card : undefined;
});
const pendingRelay = computed(() => {
  const relay = session.value?.work_relay;
  return !!relay && !["done", "running"].includes(relay.status);
});
function showResponse() {
  show("");
  pane.value?.focusWorkResponse(pendingSuggestion.value ? "suggestion" : "relay");
}
function queueStageLabel(entry: { order_id?: string; ready?: boolean; stage?: string }) {
  if (entry.stage === "done") return t("work.queueStage.done");
  if (entry.stage === "waiting_confirm") return t("work.queueStage.waiting_confirm");
  if (entry.stage === "frozen") return t("work.queueStage.frozen");
  if (entry.stage === "needs_delivery") return t("work.queueStage.needs_delivery");
  if (entry.stage === "queued") return t("work.queueStage.queued");
  if (entry.stage === "incomplete") return t("work.queueStage.incomplete");
  if (entry.stage === "in_progress") return t("work.queueStage.in_progress");
  return t(entry.order_id ? "work.queueStage.unknown" : entry.ready ? "work.queueStage.queued" : "work.queueStage.incomplete");
}
const selecting = ref(false);
const resumingTarget = ref(false);
async function selectEntry(id: string): Promise<boolean> {
  if (!id || id === selectedId.value) return true;
  if (selecting.value) return false;
  const sid = props.sessionId;
  selecting.value = true;
  error.value = "";
  try {
    await saveOpeningEdits();
    await post("/api/work/open/select", { session_id: sid, card_id: id });
    if (sid === props.sessionId) { await sync(); show("work"); return true; }
    return false;
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
    return false;
  } finally { selecting.value = false; }
}
async function resumeLinkedOrder() {
  const target = typeof route.query.workOrder === "string" ? route.query.workOrder : "";
  const targetKind = typeof route.query.workKind === "string" ? route.query.workKind : "";
  if (!target || session.value?.id !== props.sessionId) return;
  if (!viewingDraft.value && session.value?.work_id === target && (!targetKind || targetKind === session.value.work_kind)) {
    show("work");
    void router.replace({ path: route.path });
    return;
  }
  const entry = queue.value.find(c => c.order_id === target && (!targetKind || c.kind === targetKind));
  if (!entry || session.value?.active_turn_id) {
    const reason = session.value?.active_turn_id ? "busy" : "unbound";
    void router.replace({
      path: "/ledger",
      query: { tab: "mine", order: target, kind: targetKind || entry?.kind, in_progress: "1", resume_reason: reason },
    });
    return;
  }
  const sid = props.sessionId;
  resumingTarget.value = true;
  try {
    const ok = await selectEntry(entry.id);
    if (sid !== props.sessionId || route.query.workOrder !== target) return;
    if (ok && session.value?.id === sid && session.value?.work_id === target) {
      show("work");
      void router.replace({ path: route.path });
    } else {
      void router.replace({
        path: "/ledger",
        query: { tab: "mine", order: target, kind: targetKind || entry.kind, in_progress: "1", resume_reason: "changed" },
      });
    }
  } finally {
    resumingTarget.value = false;
  }
}
watch(() => route.query.workOrder, resumeLinkedOrder);
const attention = computed(() => Boolean(work.value?.frozen || work.value?.steps?.some((s) => s.waiting_confirm)));

function state() {
  try {
    return JSON.parse(localStorage.getItem("pulla.workbench." + props.sessionId) || "{}");
  } catch {
    return {};
  }
}

function show(value: string) {
  active.value = value;
  emit("panelOpen", Boolean(value));
  if (value && window.innerWidth < 1440) {
    pane.value?.closeFiles();
  }
  if (value === "browser") browserSeen.value = true;
  if (value === "work") workSeen.value = true;
  if (props.sessionId) {
    localStorage.setItem(
      "pulla.workbench." + props.sessionId,
      JSON.stringify({
        active: value,
        wide: wide.value,
        workSeen: workSeen.value,
        browserSeen: browserSeen.value,
      }),
    );
  }
}

function resize() {
  wide.value = !wide.value;
  panelWidth.value = 0;
  localStorage.removeItem("pulla.workbench.width");
  show(active.value);
}

function startPanelResize(event: MouseEvent) {
  event.preventDefault();
  const startX = event.clientX;
  const panelEl = (event.currentTarget as HTMLElement)?.nextElementSibling as HTMLElement | null;
  const startW = panelWidth.value || panelEl?.getBoundingClientRect().width || (wide.value ? 640 : 420);
  document.body.style.cursor = "col-resize";
  document.body.style.userSelect = "none";
  const onMove = (e: MouseEvent) => {
    const shellWidth = panelEl?.parentElement?.clientWidth || window.innerWidth;
    const maxW = Math.max(300, shellWidth - 306);
    const next = Math.max(300, Math.min(maxW, startW + (startX - e.clientX)));
    panelWidth.value = Math.round(next);
    wide.value = next >= 560;
  };
  const onUp = () => {
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
    if (panelWidth.value) localStorage.setItem("pulla.workbench.width", String(panelWidth.value));
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
}

function onFilesOpen() {
  if (window.innerWidth < 1440 && active.value) show("");
}
function onOpeningChanged(message?: string, sid?: string) {
  if (!props.sessionId && sid) { emit("created", sid); return; }
  opening.value = false;
  preselectedTemplate.value = "";
  try { if (props.sessionId) sessionStorage.removeItem("pulla.ephemeral_open." + props.sessionId); } catch {}
  onWorkChanged(message);
}

function resetPanelWidth() {
  panelWidth.value = 0;
  wide.value = false;
  localStorage.removeItem("pulla.workbench.width");
}

watch(
  () => [props.sessionId, launchKey.value] as const,
  ([sid]) => {
    error.value = "";
    launchMeta.value = undefined;
    draft.value = undefined;
    session.value = null;
    focusNotice.value = "";
    clearTimeout(focusNoticeTimer);
    opening.value = false;
    preselectedTemplate.value = "";
    handoff.value = false;
    const s = state();
    active.value = window.innerWidth <= 768 ? "" : s.active || "";
    emit("panelOpen", Boolean(active.value));
    workSeen.value = !!s.workSeen;
    browserSeen.value = !!s.browserSeen;
    wide.value = !!s.wide;
    if (launchKind.value) {
      const kind = launchKind.value;
      const parent = typeof route.query.continues === "string" ? route.query.continues : undefined;
      draft.value = { kind, continues: parent, allow_new_from_active: !!parent, continues_kind: typeof route.query.continues_kind === "string" ? route.query.continues_kind : undefined };
      preselectedTemplate.value = kind;
      try {
        const cached = JSON.parse(history.state?.openingTemplate || "null");
        if (cached?.kind === kind) launchMeta.value = cached;
      } catch {}
      opening.value = true;
      show("work");
      return;
    }
    if (sid) {
      try {
        const queuedKind = sessionStorage.getItem("pulla.open_template." + sid);
        if (queuedKind) {
          sessionStorage.removeItem("pulla.open_template." + sid);
          preselectedTemplate.value = queuedKind;
          opening.value = true;
          show("work");
        }
      } catch {}
    }
  },
  { immediate: true },
);

let queued = false;
function updated(detail: ChatSessionDetail) {
  if (detail.id !== props.sessionId) return;
  if (detail.builder_id) {
    void router.replace("/admin/templates/" + detail.builder_id + "/studio/" + detail.id);
    return;
  }
  const old = session.value;
  if (old?.work?.revision !== detail.work?.revision || detail.active_turn_id) error.value = "";
  session.value = detail;
  if (!old && route.query.workOrder) resumeLinkedOrder();
  showFocusNotice(detail.work as Order | undefined);
  const bound = detail.work_id || detail.builder_id;
  if (
    (bound && ((old && bound !== (old.work_id || old.builder_id)) || !workSeen.value)) ||
    detail.work_card?.type === "opening"
  ) {
    if (window.innerWidth > 768) show("work");
  }
  if (window.innerWidth > 768 && detail.browser_used && !browserSeen.value) show("browser");
  if (queued) {
    queued = false;
    void openWorkbench();
  }
  // SessionList already loads on mount and when the active session changes.
  if (old && (detail.updated_at !== old.updated_at || detail.title !== old.title ||
      detail.work_id !== old.work_id || detail.work_kind !== old.work_kind ||
      detail.work?.status !== old.work?.status || detail.work?.subject !== old.work?.subject)) emit("changed");
}

async function sync() {
  await pane.value?.syncWork();
}

const continuing = ref(false);
async function continueWork(order: Order, step: string, text: string) {
  const sid = props.sessionId;
  if (!sid || selecting.value || continuing.value || session.value?.active_turn_id) return;
  continuing.value = true;
  error.value = "";
  try {
    await api.continueWork(sid, order, step, text);
  } catch (e) {
    if (sid === props.sessionId) error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    try { if (sid === props.sessionId) await sync(); }
    catch { if (sid === props.sessionId) error.value ||= t("work.operationFailed"); }
    continuing.value = false;
  }
}

async function onWorkChanged(relay?: string, focused?: Order) {
  if (focused) pane.value?.applyWork(focused);
  showFocusNotice(focused);
  if (relay) await pane.value?.relayWork(relay);
  else await sync();
}

async function onOpeningCancel(msg?: string) {
  if (launchKind.value) {
    try {
      await pane.value?.cancelDraftOpening();
      const back = history.state?.back;
      if (typeof back === "string" && router.resolve(back).path === "/ledger") router.back();
      else await router.replace("/ledger");
    } catch (e) { error.value = e instanceof Error ? e.message : t("work.operationFailed"); }
    return;
  }
  opening.value = false;
  preselectedTemplate.value = "";
  const sid = props.sessionId;
  let isEphemeral = false;
  if (sid) {
    try {
      isEphemeral = sessionStorage.getItem("pulla.ephemeral_open." + sid) === "1";
      sessionStorage.removeItem("pulla.ephemeral_open." + sid);
    } catch {}
  }
  const hasMessages = Boolean(session.value?.messages?.length);
  if (sid && isEphemeral && !hasMessages && !work.value) {
    try {
      await api.deleteSession(sid, true);
      emit("deleted");
      return;
    } catch {
      // fall through
    }
  }
  if (msg) await onWorkChanged(msg);
  else await sync();
}

async function openWorkbench() {
  try {
    if (!props.sessionId) {
      if (!pane.value) return;
      const sid = await pane.value.ensureDraftSession();
      await pane.value.uploadPending(sid);
      queued = true;
      emit("created", sid);
      return;
    }
    show("work");
    if (!work.value) {
      works.value = (await api.listWorks()).works;
      if (admin.value) drafts.value = (await api.listTemplates()).templates;
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  }
}

function launchTemplate(template: CatalogueItem) {
  return router.push(openingLocation(template));
}

async function design() {
  try {
    await pane.value?.uploadPending(props.sessionId);
    await router.push(await designSession(chooseDraft.value, undefined, false, props.sessionId));
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  }
}

async function bind(w: WorkSummary) {
  try {
    await api.bindWork(props.sessionId, w.kind, w.order_id || w.id || "");
    await sync();
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  }
}

let timer: ReturnType<typeof setInterval>;
let lastFocusSync = 0;
async function pollBrowserStatus() {
  if (document.hidden || !session.value?.browser?.available) return;
  if (active.value !== "browser" && !browserSeen.value) return;
  try {
    const result = await api.browserStatus();
    if (result.control === "human" && !handoff.value) show("browser");
    handoff.value = result.control === "human";
  } catch {}
}
function onWindowFocus() {
  if (document.hidden) return;
  void pollBrowserStatus();
  if (!props.sessionId || !work.value) return;
  const nowTs = Date.now();
  if (nowTs - lastFocusSync < 3000) return;
  lastFocusSync = nowTs;
  void sync();
}
onMounted(() => {
  api
    .me()
    .then((r) => {
      admin.value = r.can_design_templates;
      modelConfigured.value = r.model_configured !== false;
    })
    .catch(() => {});
  window.addEventListener("focus", onWindowFocus);
  document.addEventListener("visibilitychange", onWindowFocus);
  timer = setInterval(() => {
    void pollBrowserStatus();
  }, 3500);
});
onUnmounted(() => {
  clearInterval(timer);
  clearTimeout(focusNoticeTimer);
  window.removeEventListener("focus", onWindowFocus);
  document.removeEventListener("visibilitychange", onWindowFocus);
});
</script>

<template>
  <main class="shell chat-shell">
    <SessionPane
      :opening-in-panel="active === 'work'"
      :switching-work="resumingTarget || selecting"
      :opening-launch-key="launchKey" :opening-template="launchMeta" :opening-kind="launchKind"
      :create-opening-session="launchKind ? createOpeningSession : undefined" :save-opening-edits="saveOpeningEdits"
      ref="pane"
      :session-id="sessionId"
      @updated="updated"
      @changed="emit('changed')"
      @deleted="emit('deleted')"
      @created="emit('created', $event)"
      @browser="show('browser'); void pollBrowserStatus()"
      @handoff="show('browser'); void pollBrowserStatus()"
      @workbench="openWorkbench"
      @launch-template="launchTemplate"
      @files-open="onFilesOpen"
    />

    <div
      v-if="active"
      class="pane-resizer"
      :title="t('work.workbench.resizeTitle')"
      @mousedown="startPanelResize"
      @dblclick="resetPanelWidth"
    />
    <aside
      v-if="active || opening || session?.work_card?.type === 'opening'"
      v-show="active"
      class="work-panel"
      :class="{ expanded: wide }"
      :style="panelWidth ? { '--work-panel-width': panelWidth + 'px' } : undefined"
    >
      <header class="wb-head" :class="{ 'wb-running': active === 'work' && work?.steps }">
        <div class="wb-top">
          <div v-if="workSeen && browserSeen" class="segmented">
            <button
              type="button"
              class="seg-btn"
              :class="{ active: active === 'work' }"
              :aria-pressed="active === 'work'"
              @click="show('work')"
            >
              {{ t("work.workbench.tabWork") }}
            </button>
            <button
              type="button"
              class="seg-btn"
              :class="{ active: active === 'browser' }"
              :aria-pressed="active === 'browser'"
              @click="show('browser')"
            >
              {{ t("work.workbench.tabBrowser") }}
            </button>
          </div>
          <span v-else-if="active !== 'work' || !work?.steps" class="wb-kicker">{{ active === "browser" ? t("work.workbench.tabBrowser") : t("work.workbench.tabWork") }}</span>
          <details v-if="active === 'work' && work?.steps" :key="work.order_id" class="wb-info">
            <summary :title="work.title" :aria-label="t('work.track.details') + ' · ' + work.title">
              <span>{{ work.title }}</span>
              <small v-if="work.related_cases?.length">{{ t("work.workbench.caseCount", { count: work.related_cases.length }) }}</small>
            </summary>
            <div class="wb-extra">
              <strong>{{ work.title }}</strong>
              <p class="muted"><template v-if="work.template_version">v{{ work.template_version }} · </template>{{ work.order_id }}</p>
              <p v-if="work.subject && work.subject !== work.intent">{{ work.subject }}</p>
              <p>{{ t("work.subject.openingIntent", { intent: work.intent }) }}</p>
              <p v-if="work.related_cases?.length">{{ t("work.workbench.relatedCases", { count: work.related_cases.length }) }}</p>
              <ul v-if="work?.related_cases?.length" class="wb-related-list">
                <li v-for="rc in work.related_cases" :key="rc.order_id">
                  <RouterLink :to="{ path: '/ledger', query: { kind: rc.kind, order: rc.order_id } }">
                    <strong>{{ rc.intent }}</strong>
                    <span class="muted"> · {{ rc.owner }}</span>
                  </RouterLink>
                </li>
              </ul>
              <p v-if="work?.recommended_skills?.length" class="muted" style="margin: 6px 0 0; font-size: 11.5px">
                {{ t("work.workbench.recommendedMethods", { skills: work.recommended_skills.join(t("work.listSep")) }) }}
              </p>
            </div>
          </details>
          <div class="wb-controls">
            <button
              class="btn ghost icon-btn wb-icon-btn"
              type="button"
              :title="wide ? t('work.workbench.standard') : t('work.workbench.expand')"
              :aria-label="wide ? t('work.workbench.standard') : t('work.workbench.expand')"
              @click="resize"
            >
              <NavIcon :name="wide ? 'shrink' : 'expand'" :size="15" />
            </button>
            <button
              class="btn ghost icon-btn wb-icon-btn"
              type="button"
              :title="t('work.workbench.closeAria')"
              :aria-label="t('work.workbench.closeAria')"
              @click="show('')"
            >
              <NavIcon name="close" :size="15" />
            </button>
          </div>
        </div>
        <h2 v-if="active === 'work' && !work?.steps" class="wb-opening-title">{{ work?.title || t("work.workbench.defaultTitle") }}</h2>
      </header>

      <BrowserPane embedded v-if="active === 'browser'" :status="session?.browser" @close="show('')" />

      <div v-show="active !== 'browser'" class="wb-body" :class="{ 'wb-run-body': Boolean(work?.steps), 'wb-opening-body': !work?.steps && (opening || session?.work_card?.type === 'opening') }">
        <div class="work-queue" v-if="queue.length > 1 || (queue.length && !selectedId)">
          <select :value="selectedId || ''" :disabled="selecting || continuing || !!session?.active_turn_id"
            :aria-label="t('work.batch')" @change="selectEntry(($event.target as HTMLSelectElement).value)">
            <option disabled value="">{{ t("work.batch") }}</option>
            <option v-for="(entry, index) in queue" :value="entry.id" :key="entry.id">
              {{ index + 1 }}/{{ queue.length }} · {{ queueStageLabel(entry) }} · {{ entry.intent || entry.title }}
            </option>
          </select>
          <button v-if="nextDraft" class="btn compact" type="button"
            :disabled="selecting || continuing || !!session?.active_turn_id" @click="selectEntry(nextDraft.id)">
            {{ t("work.nextDraft") }}
          </button>
        </div>
        <button v-if="work?.steps && (pendingSuggestion || pendingRelay)" class="work-in-chat" type="button" @click="showResponse">
          {{ pendingSuggestion ? t(pendingSuggestion.action === "finish" ? "work.reviewFinish" : "work.reviewHandoff") : t("work.reviewRelay") }} →
        </button>
        <p v-if="focusNotice && work?.steps" class="notice-bar" role="status">{{ focusNotice }}</p>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <LampTrack
          v-if="work?.steps && !resumingTarget"
          :order="work"
          :key="work.order_id" :running="continuing || selecting || resumingTarget || !!session?.active_turn_id"
          :model-configured="hasModel"
          @continue-work="continueWork"
          :waiting-for-user="!!session?.pending_permissions?.length || !!pendingSuggestion"
          :sid="sessionId"
          :card="session?.work_card"
          @changed="onWorkChanged"
          @deleted="sync"
        />
        <OpeningCard
          v-else-if="opening || session?.work_card?.type === 'opening'"
          :sid="sessionId"
          :card="session?.work_card"
          :batch="queue.length > 1" :running="!!session?.active_turn_id || continuing || selecting"
          :model-configured="hasModel"
          :initial-kind="preselectedTemplate" :key="sessionId || launchKey || 'opening'"
          :launch="Boolean(launchKind)" :parent-id="launchKind ? draft?.continues : undefined" :parent-kind="launchKind ? draft?.continues_kind : undefined"
          ref="form" :ensure-session="ensureFormSession" @draft="setDraft" @metadata="launchMeta = $event"
          @changed="onOpeningChanged"
          @cancel="onOpeningCancel"
        />
        <div v-else-if="!resumingTarget" class="wb-empty-stack">
          <article class="wb-guide-card primary-guide">
            <h3>{{ t("work.workbench.startTitle") }}</h3>
            <p class="muted">{{ t("work.workbench.startDesc") }}</p>
            <button class="btn primary" type="button" @click="opening = true">{{ t("work.workbench.startBtn") }}</button>
          </article>

          <article v-if="works.length" class="wb-guide-card">
            <h3>{{ t("work.workbench.resumeTitle") }}</h3>
            <p class="muted">{{ t("work.workbench.resumeDesc") }}</p>
            <select @change="bind(works[Number(($event.target as HTMLSelectElement).value)])">
              <option selected disabled>{{ t("work.workbench.selectOrder") }}</option>
              <option v-for="(w, i) in works" :key="w.order_id || w.id || i" :value="i">
                {{ w.intent || w.title || t("work.workbench.unnamedOrder") }}
              </option>
            </select>
          </article>

          <article v-if="admin" class="wb-guide-card">
            <h3>{{ t("work.workbench.designTitle") }}</h3>
            <p class="muted">{{ t("work.workbench.designDesc") }}</p>
            <div class="wb-design-row">
              <select v-model="chooseDraft">
                <option value="">{{ t("work.workbench.newBlankTemplate") }}</option>
                <option v-for="d in drafts" :key="d.id" :value="d.id">{{ d.title || t("work.workbench.unnamedTemplate") }}</option>
              </select>
              <button class="btn soft" type="button" @click="design">
                {{ chooseDraft ? t("work.workbench.continueDesign") : t("work.workbench.newTemplate") }}
              </button>
            </div>
          </article>
        </div>
      </div>
    </aside>

    <aside v-if="!active && (workSeen || browserSeen)" class="pane-dock lamp-dock">
      <button v-if="workSeen" type="button" class="dock-btn" :class="{ urgent: attention }" @click="show('work')">
        <i v-if="attention" class="attention" :aria-label="t('work.workbench.attentionAria')" />
        <span>{{ t("work.workbench.dockWork") }}</span>
      </button>
      <button v-if="browserSeen" type="button" class="dock-btn" @click="show('browser')">
        <span>{{ t("work.workbench.dockBrowser") }}</span>
      </button>
    </aside>
  </main>
</template>

<style scoped>
.wb-head {
  flex: 0 0 auto;
  min-width: 0;
  min-height: 56px;
  padding: 10px 16px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  background: var(--card, #fff);
  border-bottom: 1px solid var(--line);
}
.wb-top {
  flex-wrap: wrap;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.wb-kicker {
  font-size: 12px;
  font-weight: 600;
  color: var(--muted);
  letter-spacing: 0.04em;
}
.wb-controls {
  display: flex;
  align-items: center;
  gap: 2px;
}
.wb-icon-btn {
  width: 28px;
  height: 28px;
  padding: 0;
  border-radius: 6px;
  color: var(--muted);
}
.wb-icon-btn:hover {
  color: var(--ink);
}
.wb-opening-title { margin: 8px 0 0; font-size: 17px; }
.wb-running { min-height: 56px; padding: 8px 12px 8px 16px; border-bottom: 1px solid var(--line); max-height: 32%; overflow-y: auto; }
.wb-running .wb-top { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 4px; align-items: start; }
.wb-running .segmented { grid-column: 1; grid-row: 1; justify-self: start; max-width: 100%; }
.wb-running .wb-controls { grid-column: 2; grid-row: 1; }
.wb-info { grid-column: 1 / -1; min-width: 0; }
.wb-info:first-child { grid-row: 1; grid-column: 1; }
.wb-info:first-child[open] { grid-column: 1 / -1; }
.wb-info:first-child[open] summary { padding-right: 108px; }
.wb-info summary { display: flex; gap: 4px; align-items: center; min-height: 32px; color: var(--muted); font-size: 12px; }
.wb-info summary::before { flex-shrink: 0; }
.wb-info summary span { white-space: nowrap; text-overflow: ellipsis; overflow: hidden; }
.wb-info summary small { color: var(--brand); white-space: nowrap; font-size: 11px; }
.wb-extra { font-size: 12px; padding: 10px 12px; background: var(--surface-soft, #faf7f2); border-radius: 8px; overflow-wrap: anywhere; }
.wb-extra p { margin: 4px 0 0; }
.wb-collab-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.wb-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 7px;
  border-radius: 5px;
  background: #f3ede2;
  color: var(--ink);
  font-size: 11.5px;
}
.wb-pill.reviewer {
  background: #fbf1df;
  color: #8a4b12;
  font-weight: 500;
}
.wb-pill.muted-pill {
  background: #ece8e0;
  color: var(--muted);
}
.wb-collab-box {
  margin-top: 10px;
  padding: 12px;
  border-radius: 12px;
  background: #faf7f2;
  border: 1px solid var(--line);
  display: grid;
  gap: 10px;
}
.wb-collab-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.wb-collab-notice {
  margin: 8px 0 0;
  padding: 7px 10px;
  border-radius: 8px;
  background: #edf6ee;
  color: #246134;
  font-size: 12px;
}
.wb-related-list {
  list-style: none;
  margin: 6px 0 0;
  padding: 0;
  display: grid;
  gap: 5px;
}
.wb-related-list a {
  color: var(--ink);
  text-decoration: none;
  display: block;
}
.wb-related-list a:hover strong {
  color: #8a4b12;
  text-decoration: underline;
}
.work-in-chat { flex:none; padding:9px 14px; border:0; border-bottom:1px solid var(--line); text-align:left;
  background:var(--surface-soft, #faf7f2); color:var(--accent, #874510); font-size:13px; font-weight:600; cursor:pointer; }
.work-in-chat:hover { text-decoration:underline; }
.work-queue { display:flex; align-items:center; flex-wrap:wrap; gap:8px; padding:7px 10px; flex:none;
  border-bottom:1px solid var(--line); background:var(--surface); }
.work-queue select { min-width:0; flex:1 1 140px; text-overflow:ellipsis; font-size:13px; }
.wb-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  padding: 16px;
  background: var(--paper, #f6f3ed);
}
.wb-body.wb-opening-body { display: flex; flex-direction: column; overflow: hidden; }
.wb-body.wb-run-body {
  padding: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.wb-empty-stack {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  gap: 12px;
}
.wb-guide-card {
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
  overflow-wrap: anywhere;
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 16px;
  display: grid;
  gap: 8px;
}
.wb-guide-card.primary-guide {
  border-color: #dec9ae;
  background: #fffdf9;
}
.wb-guide-card h3 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 600;
}
.wb-guide-card p {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.5;
}
.wb-guide-card select { width: 100%; min-width: 0; }
.wb-design-row {
  display: flex;
  gap: 8px;
  align-items: center;
}
.wb-design-row select {
  flex: 1 1 auto;
  min-width: 0;
}
.dock-btn {
  width: 34px;
  padding: 10px 4px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: #fff;
  color: var(--ink);
  font-size: 12px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  writing-mode: vertical-rl;
  letter-spacing: 0.08em;
  transition: all 140ms ease;
}
.dock-btn:hover {
  border-color: var(--brand);
  color: var(--brand);
  background: var(--brand-soft, #f4e6d3);
}
.dock-btn.urgent {
  border-color: rgba(201, 122, 22, 0.55);
  background: var(--confirm-soft, #fbf1df);
  color: #8a4b12;
}
</style>
