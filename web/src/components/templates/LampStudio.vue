<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { api, type ChatSessionDetail } from "../../api";
import { t } from "../../i18n";
import { designSession } from "../../workApi";
import BrowserPane from "../BrowserPane.vue";
import SessionPane from "../SessionPane.vue";
import DesignBoard from "../work/DesignBoard.vue";
import NavIcon from "../NavIcon.vue";

const props = defineProps<{ templateId: string; sessionId?: string }>();
const router = useRouter();
const session = ref<ChatSessionDetail>();
const pane = ref<InstanceType<typeof SessionPane>>();
const board = ref<InstanceType<typeof DesignBoard>>();
const browser = ref(false);
const wide = ref(false);
const chatWidth = ref(Number(localStorage.getItem("pulla.studio.chatWidth")) || 0);
const mobileChat = ref(false);

const studioGridStyle = computed(() =>
  chatWidth.value > 0
    ? { "--studio-chat-width": `min(${chatWidth.value}px, 55%)` }
    : undefined,
);

function startStudioResize(event: MouseEvent) {
  event.preventDefault();
  const startX = event.clientX;
  const leftEl = (event.currentTarget as HTMLElement)?.previousElementSibling as HTMLElement | null;
  const startW = chatWidth.value || leftEl?.getBoundingClientRect().width || 420;
  document.body.style.cursor = "col-resize";
  document.body.style.userSelect = "none";
  const onMove = (e: MouseEvent) => {
    const studioWidth = leftEl?.parentElement?.clientWidth || window.innerWidth;
    const maxW = Math.max(300, studioWidth * 0.55);
    chatWidth.value = Math.round(Math.max(300, Math.min(maxW, startW + (e.clientX - startX))));
  };
  const onUp = () => {
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
    if (chatWidth.value) localStorage.setItem("pulla.studio.chatWidth", String(chatWidth.value));
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
}

function resetStudioWidth() {
  chatWidth.value = 0;
  wide.value = false;
  localStorage.removeItem("pulla.studio.chatWidth");
}
const error = ref("");
const sandboxBusy = ref(false);
const info = ref({
  title: "",
  status: "",
  statusKind: "idle" as "idle" | "saving" | "saved" | "danger",
  domain: "",
  currentVersion: 0,
  lampCount: 0,
});
const sandboxOn = computed(() => Boolean(session.value?.builder_sandbox));

async function toggleSandbox() {
  if (!props.sessionId || sandboxBusy.value) return;
  sandboxBusy.value = true;
  error.value = "";
  try {
    session.value = await api.setSessionFlags(props.sessionId, { builder_sandbox: !sandboxOn.value });
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  } finally {
    sandboxBusy.value = false;
  }
}

const ready = computed(
  () => session.value?.builder_id === props.templateId && session.value?.id === props.sessionId,
);

const showStarterHints = computed(
  () => !(session.value?.messages || []).length || info.value.lampCount === 0,
);

const statusKind = computed(() => info.value.statusKind || "idle");

watch(
  () => [props.templateId, props.sessionId],
  async (_, __, onCleanup) => {
    let live = true;
    onCleanup(() => {
      live = false;
    });
    session.value = undefined;
    error.value = "";
    browser.value = false;
    try {
      if (!props.sessionId) {
        const path = await designSession(props.templateId === "new" ? undefined : props.templateId);
        if (live) await router.replace(path);
      } else {
        const detail = await api.getSession(props.sessionId);
        if (!live) return;
        if (detail.builder_id !== props.templateId) throw new Error(t("studio.shell.sessionMismatch"));
        session.value = detail;
      }
    } catch (e) {
      if (live) error.value = e instanceof Error ? e.message : String(e);
    }
  },
  { immediate: true },
);

function mention(text: string) {
  mobileChat.value = true;
  pane.value?.mention(text);
}

async function imported() {
  try {
    await pane.value?.importedMaterials();
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  }
}

function onTitleInput(event: Event) {
  const val = (event.target as HTMLInputElement).value;
  board.value?.setTitle(val);
}
</script>

<template>
  <main v-if="ready && sessionId" class="lamp-studio" :class="{ wide, 'show-chat': mobileChat }" :style="studioGridStyle">
    <div class="mobile-switch">
      <RouterLink class="back-link" to="/admin/templates" :aria-label="t('studio.shell.backToTemplatesAria')"><NavIcon name="arrow-left" :size="14" /><span>{{ t("studio.shell.backShort") }}</span></RouterLink>
      <strong class="mobile-title" :title="!info.title || info.title === '\u672a\u547d\u540d\u6a21\u677f' ? t('studio.common.untitledWorkOrderTemplate') : info.title">{{ !info.title || info.title === "\u672a\u547d\u540d\u6a21\u677f" ? t("studio.common.untitledWorkOrderTemplate") : info.title }}</strong>
      <button class="btn compact" type="button" :aria-pressed="browser && !mobileChat" @click="browser = mobileChat || !browser; mobileChat = false">
        {{ browser && !mobileChat ? t("studio.shell.canvasTab") : t("studio.shell.browserTab") }}
      </button>
      <button class="btn compact" type="button" @click="mobileChat = !mobileChat; browser = false">
        {{ mobileChat ? t("studio.shell.canvasTab") : t("studio.shell.chatTab") }}
      </button>
    </div>

    <SessionPane
      :key="sessionId"
      ref="pane"
      :session-id="sessionId"
      studio
      @updated="
        (d) => {
          session = d;
          board?.refresh();
        }
      "
      @workbench="browser = false"
      @browser="browser = true"
      @handoff="browser = true"
    >
      <template #studio-head>
        <div class="studio-head">
          <RouterLink class="back-link" to="/admin/templates"><NavIcon name="arrow-left" :size="14" /><span>{{ t("studio.shell.backToTemplates") }}</span></RouterLink>
          <div class="studio-head-actions">
            <button
              class="btn ghost compact"
              type="button"
              :class="{ on: sandboxOn }"
              :aria-pressed="sandboxOn"
              :disabled="sandboxBusy"
              :title="sandboxOn ? t('studio.shell.sandboxOnTitle') : t('studio.shell.sandboxOffTitle')"
              @click="toggleSandbox"
            >
              {{ sandboxOn ? t("studio.shell.sandboxOn") : t("studio.shell.sandboxOff") }}
            </button>
            <RouterLink
              v-if="info.currentVersion"
              class="btn ghost compact"
              :to="`/admin/templates/${templateId}/versions`"
            >
              {{ t("studio.shell.versionsBtn") }}
            </RouterLink>
            <button
              class="btn ghost compact"
              type="button"
              :class="{ on: browser }"
              :aria-pressed="browser"
              @click="browser = !browser"
            >
              {{ browser ? t("studio.shell.returnToCanvas") : t("studio.shell.browserTab") }}
            </button>
          </div>
        </div>
        <div class="studio-name">
          <input
            class="studio-title-input"
            :value="info.title"
            :placeholder="t('studio.common.untitledWorkOrderTemplate')"
            :aria-label="t('studio.shell.templateNameAria')"
            @input="onTitleInput"
          />
          <span class="save-badge" :class="statusKind" role="status">
            <i class="save-dot" />{{ info.status || t("studio.board.statusLoading") }}
          </span>
        </div>
      </template>

      <template #quick-prompts="{ busy }">
        <div v-if="showStarterHints" class="quick-prompts">
          <button
            type="button"
            :disabled="busy"
            @click="board?.openMaterials()"
          >
            {{ t("studio.shell.quickImportBtn") }}
          </button>
          <button
            type="button"
            :disabled="busy"
            @click="mention(t('studio.shell.quickSandboxPrompt'))"
          >
            {{ t("studio.shell.quickSandboxBtn") }}
          </button>
        </div>
      </template>
    </SessionPane>

    <div
      class="pane-resizer studio-resizer"
      :title="t('studio.shell.resizerTitle')"
      @mousedown="startStudioResize"
      @dblclick="resetStudioWidth"
    />

    <div class="studio-stage">
      <div v-if="error" class="error" style="margin: 10px 14px 0">{{ error }}</div>
      <DesignBoard
        v-show="!browser"
        ref="board"
        :key="templateId"
        :tid="templateId"
        :sid="sessionId"
        :expanded="wide"
        @resize="wide = !wide"
        @info="info = $event"
        @mention="mention"
        @imported="imported"
        @assistant="
          browser = false;
          mobileChat = false;
          pane?.syncWork();
        "
      />
      <div v-if="browser" class="studio-browser">
        <div class="studio-browser-toolbar">
          <button class="btn ghost compact back-inline-btn" type="button" @click="browser = false"><NavIcon name="arrow-left" :size="14" /><span>{{ t("studio.shell.backToCanvas") }}</span></button>
          <strong>{{ t("studio.shell.browserTitle") }}</strong>
          <button class="btn ghost compact" type="button" @click="wide = !wide; chatWidth = 0">{{ wide ? t("studio.shell.standardSize") : t("studio.shell.expandSize") }}</button>
        </div>
        <BrowserPane embedded :status="session?.browser" @close="browser = false" />
      </div>
    </div>
  </main>

  <div v-else class="empty">
    <p>{{ error || t("studio.shell.openingTemplate") }}</p>
    <RouterLink v-if="error" class="btn ghost" to="/admin/templates">{{ t("studio.shell.backToTemplatesBtn") }}</RouterLink>
  </div>
</template>

<style scoped>
.lamp-studio {
  display: grid;
  grid-template-columns: minmax(280px, var(--studio-chat-width, 39%)) 8px minmax(0, 1fr);
  height: 100%;
  min-height: 0;
  overflow: hidden;
}
.lamp-studio.wide {
  grid-template-columns: minmax(280px, var(--studio-chat-width, 28%)) 8px minmax(0, 1fr);
}
.studio-browser { flex: 1 1 auto; min-height: 0; display: flex; flex-direction: column; }
.studio-stage {
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.studio-head,
.studio-browser-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.studio-head, .studio-head-actions, .studio-browser-toolbar { flex-wrap: wrap; }
.studio-browser-toolbar { flex: 0 0 auto; }
.studio-browser-toolbar strong { flex: 1; text-align: center; }
.studio-head-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}
.back-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  color: var(--muted);
  text-decoration: none;
  padding: 3px 6px;
  border-radius: 7px;
  margin-left: -6px;
  transition: background 140ms, color 140ms;
}
.back-inline-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.back-link:hover {
  background: var(--paper, #f6f3ed);
  color: var(--ink);
}
.studio-name {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: 8px 0 2px;
}
.studio-title-input {
  flex: 1 1 auto;
  min-width: 0;
  border: 1px solid transparent;
  background: transparent;
  border-radius: 8px;
  padding: 4px 6px;
  margin-left: -6px;
  font-size: 18px;
  font-weight: 650;
  color: var(--ink);
  transition: border-color 140ms, background 140ms;
}
.studio-title-input:hover {
  background: var(--paper, #f6f3ed);
}
.studio-title-input:focus {
  outline: none;
  border-color: var(--brand);
  background: #fff;
}
.save-badge {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  color: var(--muted);
  padding: 2px 7px;
  border-radius: 4px;
  background: var(--paper, #f6f3ed);
  white-space: nowrap;
}
.save-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #b9ae9c;
}
.save-badge.saved {
  color: var(--good);
  background: var(--good-soft, #e6f3eb);
}
.save-badge.saved .save-dot {
  background: var(--good);
}
.save-badge.saving {
  color: var(--brand);
  background: var(--brand-soft, #f4e6d3);
}
.save-badge.saving .save-dot {
  background: var(--brand);
}
.save-badge.danger {
  color: var(--danger);
  background: #fbeae9;
}
.save-badge.danger .save-dot {
  background: var(--danger);
}
.quick-prompts {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0 0 10px;
}
.quick-prompts button {
  font: inherit;
  font-size: 12px;
  border: 1px solid var(--line, #e6dfd3);
  border-radius: 6px;
  background: var(--surface-soft, #f9f6f0);
  color: var(--ink-soft, #3a352e);
  padding: 5px 10px;
  cursor: pointer;
  transition: background-color 140ms ease, border-color 140ms ease;
}
.quick-prompts button:hover:not(:disabled) {
  background: #f4e6d3;
  border-color: rgba(138, 75, 18, 0.45);
}
.studio-browser-toolbar {
  padding: 10px 16px;
  border-bottom: 1px solid var(--line);
  background: #fff;
  font-size: 13px;
}
.studio-stage :deep(.browser-pane) {
  min-height: 0;
  flex: 1;
  width: 100%;
}
.mobile-switch {
  display: none;
}
@media (max-width: 760px) {
  .lamp-studio,
  .lamp-studio.wide {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto minmax(0, 1fr);
  }
  .mobile-switch {
    display: flex;
    align-items: center;
    gap: 5px;
    background: #faf7f2;
    padding: 6px 12px;
    border-bottom: 1px solid var(--line);
  }
  .mobile-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; }
  .mobile-switch .btn, .mobile-switch .back-link { flex: 0 0 auto; white-space: nowrap; }
  .studio-head .back-link, .studio-head-actions > button[aria-pressed]:last-child { display: none; }
  .lamp-studio:not(.show-chat) > :deep(.chat-pane),
  .lamp-studio.show-chat .studio-stage,
  .studio-resizer {
    display: none;
  }
}
</style>
