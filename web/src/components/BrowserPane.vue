<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type RFB from "@novnc/novnc";
import { api, type BrowserFrame, type BrowserInput, type BrowserStatus } from "../api";
import { t } from "../i18n";
import NavIcon from "./NavIcon.vue";

// Live VNC stream (container mode, zero CDP polling) with frame-preview fallback
// for host-local Chrome. Typed text is never shown or stored here.
const props = defineProps<{ status?: BrowserStatus | null; embedded?: boolean }>();
const emit = defineEmits<{ close: [] }>();

const status = ref<BrowserStatus | null>(props.status || null);
const frame = ref<BrowserFrame | null>(null);
const error = ref("");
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
const human = computed(() => (status.value?.control || frame.value?.control) === "human");
const started = computed(() => Boolean(status.value?.started ?? frame.value?.started));
const handoffReason = computed(() => frame.value?.reason || status.value?.reason_for_human || "");
const src = computed(() => (frame.value?.data ? `data:${frame.value.mime || "image/jpeg"};base64,${frame.value.data}` : ""));
const tabs = computed(() => frame.value?.tabs || status.value?.tabs || []);
const agentBusy = computed(() => !human.value && Boolean(status.value?.busy));
const controlLabel = computed(() =>
  human.value
    ? t("browser.controlHuman")
    : agentBusy.value
      ? t("browser.controlAgent")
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
let inflight = false;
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

async function refreshStatus() {
  try {
    const next = await api.browserStatus();
    status.value = next;
    if (frame.value) frame.value = { ...frame.value, control: next.control, reason: next.reason_for_human };
    const activeTab = (next.tabs || []).find((t) => t.active) || next.tabs?.[0];
    if (!editingAddress.value && activeTab?.url) address.value = activeTab.url;
  } catch (err) {
    status.value = { available: false, reason: err instanceof Error ? err.message : t("browser.statusFailed") };
  }
}

async function poll(start = false) {
  if (isVnc.value) {
    if (start || status.value?.started) await connectVnc(start);
    return;
  }
  if (inflight || !status.value?.available) return;
  inflight = true;
  try {
    const pane = surface.value;
    const size = pane?.clientWidth && pane.clientHeight && !document.hidden && !agentBusy.value
      ? { width: pane.clientWidth, height: pane.clientHeight }
      : undefined;
    const next = await api.browserPreview(start, "", size);
    frame.value = next;
    if (!editingAddress.value && next.url) address.value = next.url;
    error.value = "";
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    inflight = false;
  }
}

function schedule() {
  if (!alive) return;
  if (timer) clearTimeout(timer);
  const hidden = typeof document !== "undefined" && document.hidden;
  const delay = isVnc.value ? (hidden ? 6000 : human.value || agentBusy.value ? 1000 : 2000) : hidden ? 5000 : human.value ? 500 : started.value ? 1500 : 4000;
  timer = setTimeout(async () => {
    if (isVnc.value) {
      await refreshStatus();
      if (status.value?.started && !vncConnected.value && !vncConnecting.value) {
        await connectVnc(false);
      }
      schedule();
      return;
    }
    await refreshStatus();
    if (status.value?.control === "human" && !frame.value?.started) await poll(true);
    else if (status.value?.started || started.value) await poll();
    schedule();
  }, delay);
}

async function takeover() {
  busy.value = true;
  error.value = "";
  try {
    await api.browserTakeover();
    await refreshStatus();
    if (isVnc.value) {
      await connectVnc(true);
      if (rfbClient) {
        rfbClient.viewOnly = false;
        rfbClient.focus();
      }
    } else {
      await poll(true);
      surface.value?.focus();
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = false;
    schedule();
  }
}

async function openBrowser() {
  busy.value = true;
  error.value = "";
  try {
    if (isVnc.value) await connectVnc(true);
    else await poll(true);
    await refreshStatus();
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally { busy.value = false; schedule(); }
}

async function release() {
  busy.value = true;
  try {
    await flushText();
    await api.browserRelease();
    await refreshStatus();
    if (isVnc.value) {
      if (rfbClient) rfbClient.viewOnly = true;
    } else {
      await poll();
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = false;
  }
}

async function send(input: BrowserInput) {
  if (!human.value) return;
  try {
    await api.browserInput(input);
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  }
  if (isVnc.value) void refreshStatus();
  else void poll();
}

function point(event: MouseEvent | WheelEvent) {
  const img = image.value;
  const viewport = frame.value?.viewport;
  if (!img || !viewport) return null;
  const rect = img.getBoundingClientRect();
  const x = ((event.clientX - rect.left) / rect.width) * viewport.width;
  const y = ((event.clientY - rect.top) / rect.height) * viewport.height;
  return {
    x: Math.max(0, Math.min(viewport.width - 1, Math.round(x))),
    y: Math.max(0, Math.min(viewport.height - 1, Math.round(y))),
  };
}

let dragStart: { x: number; y: number } | null = null;
let suppressClick = false;

function onMouseDown(event: MouseEvent) {
  if (!human.value || event.button !== 0) return;
  surface.value?.focus();
  dragStart = point(event);
}

async function onMouseUp(event: MouseEvent) {
  if (!human.value || event.button !== 0 || !dragStart) return;
  const end = point(event);
  const start = dragStart;
  dragStart = null;
  if (!end) return;
  const dist = Math.hypot(end.x - start.x, end.y - start.y);
  if (dist >= 6) {
    suppressClick = true;
    await flushText();
    await send({ kind: "drag", x: start.x, y: start.y, x2: end.x, y2: end.y, steps: 14 });
  }
}

async function onContextMenu(event: MouseEvent) {
  if (!human.value) return;
  event.preventDefault();
  surface.value?.focus();
  const at = point(event);
  if (!at) return;
  await flushText();
  await send({ kind: "right_click", ...at });
}

async function onClick(event: MouseEvent) {
  if (suppressClick) {
    suppressClick = false;
    return;
  }
  surface.value?.focus();
  const at = point(event);
  if (!at || !human.value) return;
  await flushText();
  await send({ kind: event.detail >= 2 ? "double_click" : "click", ...at });
}

let wheelX = 0;
let wheelY = 0;
let wheelTimer: ReturnType<typeof setTimeout> | null = null;
function onWheel(event: WheelEvent) {
  if (!human.value) return;
  event.preventDefault();
  wheelX += event.deltaX;
  wheelY += event.deltaY;
  const at = point(event);
  if (wheelTimer) return;
  wheelTimer = setTimeout(() => {
    const dx = wheelX;
    const dy = wheelY;
    wheelX = wheelY = 0;
    wheelTimer = null;
    void send({ kind: "scroll", dx, dy, ...(at || {}) });
  }, 120);
}

// Printable keys are batched into one "type" call; specials go as "press".
let pending = "";
let textTimer: ReturnType<typeof setTimeout> | null = null;
async function flushText() {
  if (textTimer) clearTimeout(textTimer);
  textTimer = null;
  if (!pending) return;
  const text = pending;
  pending = "";
  await send({ kind: "type", text });
}

const SPECIAL: Record<string, string> = {
  Enter: "Enter", Backspace: "Backspace", Tab: "Tab", Escape: "Escape", Delete: "Delete",
  ArrowUp: "ArrowUp", ArrowDown: "ArrowDown", ArrowLeft: "ArrowLeft", ArrowRight: "ArrowRight",
  Home: "Home", End: "End", PageUp: "PageUp", PageDown: "PageDown",
};

async function onKeydown(event: KeyboardEvent) {
  if (!human.value || event.isComposing) return;
  const combo = event.ctrlKey || event.metaKey || event.altKey;
  if (combo && event.key.toLowerCase() === "v") return; // handled by paste
  if (!combo && event.key.length === 1) {
    event.preventDefault();
    pending += event.key;
    if (textTimer) clearTimeout(textTimer);
    textTimer = setTimeout(() => void flushText(), 150);
    return;
  }
  const base = SPECIAL[event.key] || (combo && event.key.length === 1 ? event.key.toLowerCase() : "");
  if (!base) return;
  event.preventDefault();
  await flushText();
  const mods = [event.ctrlKey && "Control", event.metaKey && "Meta", event.altKey && "Alt", event.shiftKey && base.length > 1 && "Shift"].filter(Boolean);
  await send({ kind: "press", key: [...mods, base].join("+") });
}

function onCompositionEnd(event: CompositionEvent) {
  // IME (中文输入法) commits whole words.
  if (!human.value || !event.data) return;
  pending += event.data;
  void flushText();
}

async function onPaste(event: ClipboardEvent) {
  if (!human.value) return;
  const text = event.clipboardData?.getData("text/plain") || "";
  if (!text) return;
  if (isVnc.value && rfbClient) {
    rfbClient.clipboardPasteFrom(text);
    return;
  }
  event.preventDefault();
  pending += text;
  await flushText();
}

async function go() {
  editingAddress.value = false;
  if (!address.value.trim()) return;
  if (!human.value) await takeover();
  await send({ kind: "goto", url: address.value.trim() });
}

async function selectTab(id: string) {
  if (!human.value) return;
  await send({ kind: "select_tab", tab: id });
}

watch(human, (isHumanNow) => {
  if (rfbClient) {
    rfbClient.viewOnly = !isHumanNow;
    if (isHumanNow) rfbClient.focus();
  }
});

watch(() => props.status, (next) => {
  if (next && !status.value?.runtime) status.value = { ...status.value, ...next };
});

onMounted(async () => {
  await refreshStatus();
  if (isVnc.value) {
    if (status.value?.control === "human") await connectVnc(true);
    else if (status.value?.started) await connectVnc(false);
  } else if (status.value?.control === "human") {
    await poll(true);
  } else if (status.value?.started) {
    await poll();
  }
  schedule();
});

onBeforeUnmount(() => {
  alive = false;
  disconnectVnc();
  if (timer) clearTimeout(timer);
  if (textTimer) clearTimeout(textTimer);
  if (wheelTimer) clearTimeout(wheelTimer);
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
      <div class="browser-control-status" role="status" aria-live="polite" :class="{ human, agent: agentBusy }">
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
          @click="selectTab(tab.id)"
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
        tabindex="0"
        @keydown="onKeydown"
        @compositionend="onCompositionEnd"
        @paste="onPaste"
      >
        <img
          v-if="src"
          ref="image"
          :src="src"
          :alt="t('browser.frameAlt')"
          draggable="false"
          @mousedown="onMouseDown"
          @mouseup="onMouseUp"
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
          <button v-if="!started" class="btn" type="button" :disabled="busy" @click="openBrowser">{{ t("browser.openBrowser") }}</button>
          <button v-else-if="!human" class="btn" type="button" :disabled="busy || agentBusy" @click="takeover">{{ t("browser.takeover") }}</button>
          <button v-else class="btn" type="button" :disabled="busy" @click="release">{{ t("browser.release") }}</button>
        </span>
      </footer>
      <p v-if="error" class="browser-error">{{ error }}</p>
    </template>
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
.browser-surface { flex: 1; min-height: 0; margin: 0 16px; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; background: #f4f1ea; outline: none; display: flex; align-items: center; justify-content: center; }
.browser-surface.vnc-surface { align-items: stretch; justify-content: stretch; }
.browser-vnc-screen { width: 100%; height: 100%; min-height: 0; display: flex; align-items: center; justify-content: center; }
.browser-vnc-screen > div { width: 100% !important; height: 100% !important; }
.browser-surface.human { border-color: #d39b2a; box-shadow: 0 0 0 2px rgba(211, 155, 42, 0.18); }
.browser-surface.human img { cursor: pointer; }
.browser-surface img { flex: none; max-width: 100%; max-height: 100%; width: auto; height: auto; display: block; user-select: none; }
.browser-empty { color: #9a958c; padding: 32px 20px; text-align: center; font-size: 14px; align-self: center; }
.browser-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 16px 14px; }
.browser-error { color: #b4372f; font-size: 13px; padding: 0 16px 12px; margin: 0; overflow-wrap: anywhere; }
</style>
