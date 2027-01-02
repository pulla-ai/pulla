<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type RFB from "@novnc/novnc";
import { api, type BrowserFrame, type BrowserInput, type BrowserStatus } from "../api";
import { browserInputQueue, wheelDelta } from "../utils/browserInput";
import { t } from "../i18n";
import NavIcon from "./NavIcon.vue";

// Docker uses VNC. Local Chrome returns the latest frame on change.
const props = defineProps<{ status?: BrowserStatus | null; embedded?: boolean }>();
const emit = defineEmits<{ close: []; control: [human: boolean] }>();

const status = ref<BrowserStatus | null>(props.status || null);
const frame = ref<BrowserFrame | null>(null);
const error = ref("");
const previewError = ref("");
const keyboard = ref<HTMLTextAreaElement | null>(null);
const busy = ref(false);
const wide = ref(false);
const address = ref("");
const editingAddress = ref(false);
const surface = ref<HTMLElement | null>(null);
const vncScreen = ref<HTMLElement | null>(null);
const image = ref<HTMLImageElement | null>(null);
const vncConnected = ref(false);
const vncConnecting = ref(false);

const isVnc = computed(() => status.value?.view === "vnc");
const human = computed(() => status.value?.control === "human");
const started = computed(() => Boolean(status.value?.started));
const handoffReason = computed(() => status.value?.reason_for_human || "");
const src = computed(() => (frame.value?.data ? `data:${frame.value.mime || "image/jpeg"};base64,${frame.value.data}` : ""));
const tabs = computed(() => status.value?.tabs || []);
const activeUrl = computed(() => {
  const tab = tabs.value.find(item => item.active) || tabs.value[0];
  return tab?.url || frame.value?.url || "";
});
const agentBusy = computed(() => !human.value && Boolean(status.value?.busy));
const statusError = computed(() => error.value || previewError.value || status.value?.last_error || "");
const isBlank = computed(() => started.value && (!activeUrl.value || activeUrl.value === "about:blank"));
const controlLabel = computed(() =>
  human.value
    ? t("browser.controlHuman")
    : agentBusy.value
      ? t("browser.controlAgent")
      : started.value && statusError.value
        ? t("browser.controlError")
        : isBlank.value
          ? t("browser.controlBlank")
          : started.value
            ? t("browser.controlReady")
            : t("browser.controlIdle"),
);
const controlHint = computed(() =>
  human.value
    ? t("browser.hintHuman")
    : agentBusy.value
      ? t("browser.hintAgent")
      : t("browser.hintIdle"),
);

let timer: ReturnType<typeof setTimeout> | null = null;
let preview: AbortController | undefined;
let resizeObserver: ResizeObserver | undefined;
let alive = true;
let rfbClient: RFB | undefined;
let vncAttempt = 0;

function disconnectVnc() {
  vncAttempt++;
  const prev = rfbClient;
  rfbClient = undefined;
  try {
    prev?.disconnect();
  } catch {
    // ignore disconnect errors during teardown
  }
  vncConnected.value = false;
  vncConnecting.value = false;
}

async function connectVnc(start = false) {
  if (!alive || !isVnc.value || vncConnecting.value || vncConnected.value) return;
  const attempt = ++vncAttempt;
  vncConnecting.value = true;
  error.value = "";
  try {
    const [{ default: Viewer }, { ticket }] = await Promise.all([
      import("@novnc/novnc"),
      api.browserViewTicket(start),
    ]);
    if (!alive || attempt !== vncAttempt || !vncScreen.value) return;
    const viewer = new Viewer(vncScreen.value, api.browserVncUrl(ticket));
    rfbClient = viewer;
    viewer.viewOnly = !human.value;
    viewer.scaleViewport = true;
    viewer.resizeSession = false;
    // Image feeds need bounded frame bandwidth, not maximum JPEG fidelity.
    viewer.qualityLevel = 6;
    viewer.compressionLevel = 2;
    viewer.background = "#f4f1ea";
    viewer.addEventListener("connect", () => {
      if (rfbClient !== viewer) return;
      vncConnected.value = true;
      vncConnecting.value = false;
      if (human.value) viewer.focus();
    });
    viewer.addEventListener("disconnect", () => {
      if (rfbClient !== viewer) return;
      rfbClient = undefined;
      vncConnected.value = false;
      vncConnecting.value = false;
    });
    viewer.addEventListener("securityfailure", () => {
      if (rfbClient !== viewer) return;
      disconnectVnc();
      error.value = t("browser.vncSecurityFailed");
    });
  } catch (err) {
    if (alive && attempt === vncAttempt) {
      vncConnecting.value = false;
      error.value = err instanceof Error ? err.message : t("browser.vncConnectFailed");
    }
  }
}

function applyStatus(next: BrowserStatus) {
  status.value = { ...status.value, ...next };
  if (!next.started) frame.value = null;
  const tab = next.tabs?.find(t => t.active) || next.tabs?.[0];
  if (!editingAddress.value) address.value = tab?.url || "";
}

async function refreshStatus() {
  try {
    const next = await api.browserStatus();
    if (!alive) return;
    applyStatus(next);
  } catch {
    // Keep the surfaced error; the regular poll will retry.
  }
}

function pause() {
  if (timer) clearTimeout(timer);
  preview?.abort();
  preview = undefined;
}

function schedule(delay = 0) {
  if (timer) clearTimeout(timer);
  if (alive && !document.hidden && !busy.value) timer = setTimeout(() => void update(), delay);
}

// One read at a time. A static page waits in Chrome for its next frame.
// Input is independent, so the last wheel event cannot lose its refresh.
async function update(start = false) {
  if (!alive || document.hidden || preview) return;
  const request = preview = new AbortController();
  let delay = 1500;
  try {
    if (isVnc.value || !status.value?.available || (!started.value && !start) || previewError.value) {
      const next = await api.browserStatus();
      if (request.signal.aborted) return;
      applyStatus(next);
      previewError.value = "";
      await nextTick();
    }
    if (!status.value?.available) return;
    if (isVnc.value) {
      if (start || started.value) await connectVnc(start);
      delay = human.value || agentBusy.value ? 1000 : 2000;
      return;
    }
    if (!started.value && !start) return;
    const pane = surface.value;
    const size = pane?.clientWidth && pane.clientHeight && !agentBusy.value
      ? { width: pane.clientWidth, height: pane.clientHeight }
      : undefined;
    const previous = frame.value;
    const next = await api.browserPreview(start, "", size, previous?.frame_id || "0", request.signal);
    if (request.signal.aborted) return;
    if (next.started) {
      if (!next.data && next.frame_id && next.frame_id === previous?.frame_id) next.data = previous.data;
      frame.value = next;
      delay = next.frame_id ? (human.value ? 16 : 65) : human.value ? 120 : 500;
    }
    applyStatus({
      available: true, started: next.started, busy: next.busy, control: next.control,
      tabs: next.tabs, active_tab: next.tab, reason_for_human: next.reason,
      last_error: next.last_error || "",
    });
    if (!editingAddress.value && next.url) address.value = next.url;
    if (next.started && next.url && next.url !== "about:blank" && !next.last_error) error.value = "";
    previewError.value = "";
  } catch (err) {
    if (!request.signal.aborted) {
      previewError.value = err instanceof Error ? err.message : String(err);
      await refreshStatus();
    }
  } finally {
    if (preview === request) {
      preview = undefined;
      schedule(delay);
    }
  }
}

async function control(action: "open" | "takeover" | "release") {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  clearTimeout(hoverTimer);
  hoverTimer = undefined;
  pause();
  try {
    if (action === "open") {
      await update(true);
    } else {
      if (action === "release") await inputs.flush();
      if (!alive) return;
      const next = await (action === "release" ? api.browserRelease() : api.browserTakeover());
      if (!alive) return;
      applyStatus({ ...next, reason_for_human: next.reason || "", busy: false });
      if (isVnc.value && human.value) await connectVnc(true);
      else if (human.value && !editingAddress.value) {
        await nextTick();
        keyboard.value?.focus({ preventScroll: true });
      }
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = false;
    schedule();
  }
}

const inputs = browserInputQueue(async (input) => {
  await api.browserInput(input);
  if (isVnc.value || !frame.value?.frame_id) schedule();
}, (err) => {
  error.value = err instanceof Error ? err.message : String(err);
  void refreshStatus().finally(() => schedule());
});

function send(input: BrowserInput) {
  if (!human.value || busy.value) return;
  clearTimeout(hoverTimer);
  hoverTimer = undefined;
  if (input.kind !== "move") error.value = "";
  inputs.send({ tab: frame.value?.tab || undefined, ...input });
}

function point(event: MouseEvent | WheelEvent) {
  const img = image.value;
  const viewport = frame.value?.viewport;
  if (!img || !viewport) return null;
  const rect = img.getBoundingClientRect();
  if (!rect.width || !rect.height) return null;
  const x = ((event.clientX - rect.left) / rect.width) * viewport.width;
  const y = ((event.clientY - rect.top) / rect.height) * viewport.height;
  return {
    x: Math.max(0, Math.min(viewport.width - 1, Math.round(x))),
    y: Math.max(0, Math.min(viewport.height - 1, Math.round(y))),
  };
}

let dragStart: { x: number; y: number } | null = null;
let suppressClick = false;

let hoverTimer: ReturnType<typeof setTimeout> | undefined;
let hoverPoint: { x: number; y: number } | null = null;
function onMove(event: PointerEvent) {
  if (!human.value || dragStart || busy.value) return;
  hoverPoint = point(event);
  if (hoverTimer) return;
  hoverTimer = setTimeout(() => {
    hoverTimer = undefined;
    if (hoverPoint && !dragStart) send({ kind: "move", ...hoverPoint });
  }, 32);
}

function onMouseDown(event: PointerEvent) {
  if (!human.value || event.button !== 0) return;
  clearTimeout(hoverTimer);
  hoverTimer = undefined;
  keyboard.value?.focus({ preventScroll: true });
  suppressClick = false;
  dragStart = point(event);
  image.value?.setPointerCapture(event.pointerId);
}

function onMouseUp(event: PointerEvent) {
  if (!human.value || event.button !== 0 || !dragStart) return;
  const end = point(event);
  const start = dragStart;
  dragStart = null;
  if (end && Math.hypot(end.x - start.x, end.y - start.y) >= 6) {
    suppressClick = true;
    send({ kind: "drag", ...start, x2: end.x, y2: end.y, steps: 14 });
  }
}

function onContextMenu(event: MouseEvent) {
  if (!human.value) return;
  event.preventDefault();
  keyboard.value?.focus({ preventScroll: true });
  const at = point(event);
  if (at) send({ kind: "right_click", ...at });
}

function onClick(event: MouseEvent) {
  if (suppressClick || !human.value) return;
  keyboard.value?.focus({ preventScroll: true });
  const at = point(event);
  if (at) send({ kind: "click", click_count: event.detail === 2 ? 2 : 1, ...at });
}

function onWheel(event: WheelEvent) {
  if (!human.value) return;
  event.preventDefault();
  const at = point(event);
  const viewport = frame.value?.viewport;
  if (at && viewport) send({ kind: "scroll", ...at, ...wheelDelta(event, viewport.height) });
}

const SPECIAL: Record<string, string> = {
  Enter: "Enter", Backspace: "Backspace", Tab: "Tab", Escape: "Escape", Delete: "Delete",
  ArrowUp: "ArrowUp", ArrowDown: "ArrowDown", ArrowLeft: "ArrowLeft", ArrowRight: "ArrowRight",
  Home: "Home", End: "End", PageUp: "PageUp", PageDown: "PageDown",
};

function onKeydown(event: KeyboardEvent) {
  if (!human.value || event.isComposing) return;
  const combo = event.ctrlKey || event.metaKey || event.altKey;
  if (combo && event.key.toLowerCase() === "v") return; // handled by paste
  const base = SPECIAL[event.key] || (combo && event.key.length === 1 ? event.key.toLowerCase() : "");
  if (!base) return;
  event.preventDefault();
  const mods = [event.ctrlKey && "Control", event.metaKey && "Meta", event.altKey && "Alt", event.shiftKey && "Shift"].filter(Boolean);
  send({ kind: "press", key: [...mods, base].join("+") });
}

// A focusable edit surface lets the OS finish IME composition before sending.
function onText(event: Event) {
  if ((event as InputEvent).isComposing || !keyboard.value) return;
  const text = keyboard.value.value;
  keyboard.value.value = "";
  if (text) send({ kind: text.length === 1 ? "type" : "insert", text });
}

function onPaste(event: ClipboardEvent) {
  if (!human.value) return;
  const text = event.clipboardData?.getData("text/plain") || "";
  if (!text) return;
  event.preventDefault();
  if (isVnc.value && rfbClient) rfbClient.clipboardPasteFrom(text);
  else send({ kind: "insert", text });
}

async function go() {
  const url = address.value.trim();
  if (!url || busy.value) return;
  if (!human.value) await control("takeover");
  if (!human.value || !alive) return;
  editingAddress.value = false;
  keyboard.value?.focus({ preventScroll: true });
  send({ kind: "goto", url });
}

watch(human, (isHumanNow) => {
  emit("control", isHumanNow);
  if (rfbClient) {
    rfbClient.viewOnly = !isHumanNow;
    if (isHumanNow) rfbClient.focus();
  }
  if (!isHumanNow) {
    inputs.clear();
    dragStart = null;
    clearTimeout(hoverTimer);
    hoverTimer = undefined;
  }
}, { immediate: true });

watch(() => props.status, (next) => {
  if (next && !status.value?.runtime) status.value = { ...status.value, ...next };
});

function visibilityChanged() {
  clearTimeout(hoverTimer);
  hoverTimer = undefined;
  pause();
  if (!document.hidden) schedule();
}

watch(surface, (pane) => {
  resizeObserver?.disconnect();
  if (!pane) return;
  resizeObserver = new ResizeObserver(() => {
    if (!frame.value || busy.value || agentBusy.value) return;
    pause();
    schedule(80);
  });
  resizeObserver.observe(pane);
}, { flush: "post" });

onMounted(() => {
  document.addEventListener("visibilitychange", visibilityChanged);
  void update();
});

onBeforeUnmount(() => {
  alive = false;
  document.removeEventListener("visibilitychange", visibilityChanged);
  resizeObserver?.disconnect();
  pause();
  disconnectVnc();
  clearTimeout(hoverTimer);
  inputs.clear();
});
</script>

<template>
  <section class="pane browser-pane" :class="{ wide, embedded, 'human-control': human, 'agent-control': agentBusy }">
    <header v-if="!embedded" class="browser-head">
      <div class="browser-head-row">
        <div>
          <div class="brand">{{ t("browser.eyebrow") }}</div>
          <h2 class="title">{{ t("browser.title") }}</h2>
        </div>
        <div class="browser-head-actions">
          <button class="btn ghost" type="button" :title="wide ? t('browser.shrink') : t('browser.expand')" @click="wide = !wide">{{ wide ? t("browser.shrink") : t("browser.expand") }}</button>
          <button class="btn ghost" type="button" @click="emit('close')">{{ t("browser.close") }}</button>
        </div>
      </div>
      <p class="hint">{{ t("browser.loginHint") }}</p>
    </header>

    <div v-if="!status?.available" class="browser-frame">
      {{ status?.reason || t("browser.unavailable") }}
    </div>

    <template v-else>
      <div class="browser-control-status" role="status" aria-live="polite" :class="{ human, agent: agentBusy, error: started && !human && !agentBusy && Boolean(statusError) }">
        <span class="control-indicator" aria-hidden="true"></span>
        <div><strong>{{ controlLabel }}</strong><p v-if="human || agentBusy">{{ controlHint }}</p></div>
      </div>
      <div v-if="human && handoffReason" class="browser-handoff">{{ t("browser.handoffPrompt", { reason: handoffReason }) }}</div>
      <div class="browser-bar">
        <button class="btn ghost icon-btn small" type="button" :disabled="!human" :title="t('browser.back')" :aria-label="t('browser.back')" @click="send({ kind: 'back' })"><NavIcon name="arrow-left" :size="14" /></button>
        <button class="btn ghost icon-btn small" type="button" :disabled="!human" :title="t('browser.forward')" :aria-label="t('browser.forward')" @click="send({ kind: 'forward' })"><NavIcon name="arrow-right" :size="14" /></button>
        <button class="btn ghost icon-btn small" type="button" :disabled="!human" :title="t('browser.reload')" :aria-label="t('browser.reload')" @click="send({ kind: 'reload' })"><NavIcon name="refresh" :size="14" /></button>
        <input
          v-model="address"
          class="browser-address"
          type="text"
          :placeholder="t('browser.addressPlaceholder')"
          spellcheck="false"
          autocomplete="off"
          @focus="editingAddress = true"
          @blur="editingAddress = false"
          @keydown.enter.prevent="go"
        />
      </div>
      <div v-if="tabs.length > 1" class="browser-tabs">
        <button
          v-for="tab in tabs"
          :key="tab.id"
          type="button"
          class="browser-tab"
          :class="{ active: tab.active }"
          :disabled="!human"
          :title="tab.url"
          @click="send({ kind: 'select_tab', tab: tab.id })"
        >{{ tab.title || tab.url }}</button>
      </div>

      <div
        v-if="isVnc"
        class="browser-surface vnc-surface"
        :class="{ human, 'agent-active': agentBusy }"
        @paste="onPaste"
      >
        <div ref="vncScreen" class="browser-vnc-screen" v-show="vncConnected || vncConnecting"></div>
        <div v-if="!vncConnected && !vncConnecting" class="browser-empty">
          <p v-if="!started">{{ t("browser.vncIdleHint") }}</p>
          <div v-else>
            <p>{{ t("browser.vncDisconnectedHint") }}</p>
            <button class="btn" type="button" @click="connectVnc(false)">{{ t("browser.connectLive") }}</button>
          </div>
        </div>
      </div>
      <div
        v-else
        ref="surface"
        class="browser-surface"
        :class="{ human, 'agent-active': agentBusy }"
      >
        <textarea
          v-if="human"
          ref="keyboard"
          class="browser-keyboard"
          :aria-label="t('browser.frameAlt')"
          autocomplete="off"
          autocapitalize="off"
          spellcheck="false"
          @keydown="onKeydown"
          @input="onText"
          @compositionend="onText"
          @paste="onPaste"
        ></textarea>
        <img
          v-if="src"
          ref="image"
          :src="src"
          :alt="t('browser.frameAlt')"
          draggable="false"
          @pointerdown="onMouseDown"
          @pointerup="onMouseUp"
          @pointermove="onMove"
          @pointercancel="dragStart = null"
          @click="onClick"
          @contextmenu="onContextMenu"
          @wheel="onWheel"
        />
        <div v-else class="browser-empty">
          <p v-if="!started">{{ t("browser.frameIdleHint") }}</p>
          <p v-else>{{ t("browser.syncingFrame") }}</p>
        </div>
      </div>

      <footer class="browser-foot">
        <span class="muted">{{ human ? t("browser.footHuman") : started ? t("browser.footViewOnly") : t("browser.footSavedLogin") }}</span>
        <span class="browser-foot-actions">
          <button v-if="isVnc && started && !vncConnected && !vncConnecting" class="btn ghost" type="button" @click="connectVnc(false)">{{ t("browser.reconnectLive") }}</button>
          <button v-if="!started" class="btn" type="button" :disabled="busy" @click="control('open')">{{ t("browser.openBrowser") }}</button>
          <button v-else-if="!human" class="btn" type="button" :disabled="busy || agentBusy" @click="control('takeover')">{{ t("browser.takeover") }}</button>
          <button v-else class="btn" type="button" :disabled="busy" @click="control('release')">{{ t("browser.release") }}</button>
        </span>
      </footer>
    </template>
    <p v-if="statusError" class="browser-error" role="alert">{{ statusError }}</p>
  </section>
</template>

<style scoped>
.shell.chat-shell > .pane.browser-pane.browser-pane { flex: 0 0 min(560px, 46vw); }
.shell.chat-shell > .pane.browser-pane.browser-pane.wide { flex: 0 0 min(1100px, 68vw); }
.browser-pane { height: 100vh; min-height: 0; min-width: 0; }
.browser-pane.embedded { height: 100%; border: 0; }
.browser-head-actions, .browser-foot-actions { flex-shrink: 0; }
.browser-foot { flex-wrap: wrap; }
.browser-head-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.browser-head-actions { display: flex; gap: 6px; }
.browser-handoff { margin: 10px 16px 0; padding: 8px 12px; border-radius: 10px; background: #fff4df; color: #7a5200; font-size: 13px; }
.browser-control-status { display: flex; align-items: flex-start; gap: 10px; padding: 12px 16px; background: #f0eee9; color: #625c52; border-bottom: 1px solid var(--line); }
.browser-control-status strong { font-size: 14px; }
.browser-control-status p { margin: 4px 0 0; font-size: 12px; line-height: 1.5; }
.browser-control-status.human { background: #fff0d7; color: #82500e; }
.browser-control-status.agent { background: #e8f0ff; color: #234f92; }
.browser-control-status.error { background: #fdecea; color: #a62b23; }
.control-indicator { width: 9px; height: 9px; flex: 0 0 9px; border-radius: 50%; background: currentColor; margin-top: 5px; }
.agent .control-indicator { animation: control-pulse 1.5s ease-in-out infinite; }
@keyframes control-pulse { 50% { opacity: .35; } }
@media (prefers-reduced-motion: reduce) { .agent .control-indicator { animation: none; } }
.browser-surface.agent-active { border-color: #5987cb; box-shadow: 0 0 0 2px #5987cb28; }
.browser-bar { display: flex; gap: 6px; align-items: center; padding: 10px 16px 6px; }
.browser-bar .btn.small { padding: 4px 8px; min-width: 30px; }
.browser-address { flex: 1; min-width: 0; padding: 6px 10px; border: 1px solid var(--line); border-radius: 8px; font-size: 13px; background: #fff; }
.browser-tabs { display: flex; gap: 4px; padding: 0 16px 6px; overflow-x: auto; }
.browser-tab { flex: 0 0 auto; max-width: 160px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; padding: 3px 8px; border: 1px solid var(--line); border-radius: 6px; background: #faf7f0; cursor: pointer; }
.browser-tab.active { background: #fff; border-color: #bdb4a2; }
.browser-keyboard { position: absolute; inset: 0 auto auto 0; width: 1px; height: 1px; min-height: 0; padding: 0; opacity: 0; pointer-events: none; }
.browser-surface { position: relative; flex: 1; min-height: 0; margin: 0 16px; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; background: #f4f1ea; outline: none; display: flex; align-items: center; justify-content: center; }
.browser-surface.vnc-surface { align-items: stretch; justify-content: stretch; }
.browser-vnc-screen { width: 100%; height: 100%; min-height: 0; display: flex; align-items: center; justify-content: center; }
.browser-vnc-screen > div { width: 100% !important; height: 100% !important; }
.browser-surface.human { border-color: #d39b2a; box-shadow: 0 0 0 2px rgba(211, 155, 42, 0.18); }
.browser-surface.human img { cursor: pointer; touch-action: none; }
.browser-surface img { flex: none; max-width: 100%; max-height: 100%; width: auto; height: auto; display: block; user-select: none; }
.browser-empty { color: #9a958c; padding: 32px 20px; text-align: center; font-size: 14px; align-self: center; }
.browser-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 16px 14px; }
.browser-error { color: #b4372f; font-size: 13px; padding: 0 16px 12px; margin: 0; overflow-wrap: anywhere; }
</style>
