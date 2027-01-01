<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, formatShortTime, request, type ChatSessionDetail } from "../../api";
import { t } from "../../i18n";
import BrowserPane from "../BrowserPane.vue";
import DetailDrawer from "../DetailDrawer.vue";
import NavIcon from "../NavIcon.vue";
import SessionPane from "../SessionPane.vue";
import EnterpriseConnectors from "./EnterpriseConnectors.vue";
import type { System } from "../../connectors";
import { resolveStudioEntry, studioHistory, type StudioSessionItem } from "../../utils/connectorStudioEntry";
import { parseConnectorImport, type ParsedConnectorImport } from "../../utils/connectorImport";

const route = useRoute();
const router = useRouter();
const base = "/api/connectors/studio";

const sid = computed(() => String(route.params.sessionId || ""));
const recent = ref<StudioSessionItem[]>([]);
const systems = ref<Pick<System, "id" | "name" | "slug">[]>([]);
const session = ref<ChatSessionDetail>();
const systemId = computed(() => session.value?.connector_id || "");
const system = computed(() => systems.value.find((s) => s.id === systemId.value));
const historyOpen = ref(false);
const history = computed(() => studioHistory(recent.value, systemId.value));
const firstUser = computed(() => session.value?.messages.find((m) => m.role === "user"));
const activeChat = computed(() => history.value.find((s) => s.id === sid.value));
const emptyChat = computed(() => !firstUser.value && !activeChat.value?.has_user_messages &&
  !session.value?.files?.length && !activeChat.value?.has_uploads);
const lastViewed = new Map<string, string>();
let pendingImport: { sid: string; message: string } | undefined;
const pane = ref<InstanceType<typeof SessionPane>>();
const error = ref("");
const busy = ref(false);
const browser = ref(false);
const wide = ref(false);
const mobileWorkspace = ref(false);
const revision = ref(0);
const highlight = ref("");
const chatWidth = ref(Number(localStorage.getItem("pulla.connectorStudio.chatWidth")) || 0);
const importOpen = ref(false);
const importRaw = ref("");
const importBusy = ref(false);
const importError = ref("");

const parsedImport = computed<{ data?: ParsedConnectorImport; error?: string }>(() => {
  if (!importRaw.value.trim()) return {};
  try {
    return { data: parseConnectorImport(importRaw.value) };
  } catch (e) {
    return { error: formatErr(e) };
  }
});

async function submitSafeImport() {
  const parsed = parsedImport.value.data;
  if (!parsed || importBusy.value) return;
  const current = sid.value;
  importBusy.value = true;
  importError.value = "";
  try {
    // 1. Reuse existing system by slug or create a new one, sending extracted secrets straight to the encrypted test slot.
    const catalog = await request<{ connectors: (Pick<System, "id" | "name"> & { slug?: string })[] }>("/api/connectors?catalog=1");
    const existing = catalog.connectors.find((s) => s.slug === parsed.slug);
    const sysPayload: Record<string, unknown> = {
      slug: parsed.slug,
      name: existing ? undefined : parsed.name,
      base_url_test: parsed.baseUrl,
      base_url_prod: parsed.baseUrl,
      allowed_hosts: parsed.host ? [parsed.host] : [],
      allow_insecure_http: parsed.allowInsecureHttp,
      credential_fields: parsed.credentialFields,
      credentials: Object.keys(parsed.testCredentials).length ? { test: parsed.testCredentials } : {},
    };
    const savedSystem = existing
      ? await request<System>("/api/connectors/" + encodeURIComponent(existing.id), {
          method: "PUT",
          body: JSON.stringify(sysPayload),
        })
      : await request<System>("/api/connectors", {
          method: "POST",
          body: JSON.stringify(sysPayload),
        });

    let relayMsg = "";
    if (parsed.kind === "mcp") {
      const src = await request<{ name: string; tools: { name: string; readonly: boolean }[] }>("/api/connectors/sources", {
        method: "POST",
        body: JSON.stringify({
          name: parsed.slug,
          title: parsed.name,
          transport: parsed.transport,
          url: parsed.url,
          command: parsed.command,
          args: parsed.args,
          allow_insecure_http: parsed.allowInsecureHttp,
          headers: parsed.safeHeaders,
          auth_schema: parsed.authSchema,
          connector_slug: parsed.slug,
          sync: true,
        }),
      });
      const ro = (src.tools || []).filter((x) => x.readonly).length;
      const wr = (src.tools || []).length - ro;
      relayMsg = t("connector.author.importMcpRelay", {
        slug: parsed.slug,
        total: (src.tools || []).length,
        ro,
        wr,
      });
    } else {
      relayMsg = t("connector.author.importCurlRelay", {
        slug: parsed.slug,
        method: parsed.method,
        endpoint: parsed.endpoint,
        fields: parsed.credentialFields.join(", ") || "-",
        body: parsed.bodyPreview ? `\n${parsed.bodyPreview}` : "",
      });
    }

    if (current !== sid.value) return;
    await systemSaved(savedSystem.id, relayMsg);
    importOpen.value = false;
    importRaw.value = "";
  } catch (e) {
    importError.value = formatErr(e);
  } finally {
    importBusy.value = false;
  }
}

const quick = [
  ["startMcp", "promptMcp"],
  ["startScript", "promptScript"],
  ["startWeb", "promptWeb"],
] as const;

const sandboxOn = computed(() => Boolean(session.value?.builder_sandbox));
const ready = computed(() => Boolean(session.value && session.value.id === sid.value));
const studioGridStyle = computed(() =>
  chatWidth.value > 0 ? { "--studio-chat-width": `min(${chatWidth.value}px, 55%)` } : undefined,
);

function formatErr(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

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
    if (chatWidth.value) localStorage.setItem("pulla.connectorStudio.chatWidth", String(chatWidth.value));
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
}

function resetStudioWidth() {
  chatWidth.value = 0;
  wide.value = false;
  localStorage.removeItem("pulla.connectorStudio.chatWidth");
}

let generation = 0;
let listRequest = 0;
let changeRequest = 0;

async function lists() {
  const requestId = ++listRequest;
  const [r, s] = await Promise.all([
    request<{ sessions: typeof recent.value }>(base),
    request<{ connectors: typeof systems.value }>("/api/connectors?catalog=1"),
  ]);
  if (requestId !== listRequest) return;
  recent.value = r.sessions;
  systems.value = s.connectors;
}

function go(id: string, replace = false) {
  historyOpen.value = false;
  const targetPath = "/admin/connectors/studio/" + encodeURIComponent(id);
  return replace ? router.replace(targetPath) : router.push(targetPath);
}

async function createSession(target: string) {
  const created = await request<ChatSessionDetail>(base, {
    method: "POST",
    body: JSON.stringify({ connector: target }),
  });
  return created.id;
}

async function newChat() {
  const gen = generation;
  const id = await createSession(systemId.value);
  if (gen === generation) await go(id);
}

async function openEntry(query: { connector?: unknown; new?: unknown }, replace = false, message = "") {
  const gen = generation;
  const entry = resolveStudioEntry(recent.value, query, lastViewed.get(String(query.connector || "")));
  const id = entry.kind === "open" ? entry.sessionId : await createSession(entry.connector);
  if (gen !== generation) return;
  if (message) pendingImport = { sid: id, message };
  return go(id, replace);
}

function selectSystem(event: Event) {
  const select = event.target as HTMLSelectElement;
  const connector = select.value;
  // Keep the controls on the current conversation until navigation succeeds.
  select.value = systemId.value;
  if (connector !== systemId.value) void action(() => openEntry(connector ? { connector } : { new: 1 }));
}

function sessionUpdated(detail: ChatSessionDetail) {
  if (detail.id !== sid.value) return;
  // A pane update can still carry the snapshot from before the first binding.
  session.value = { ...detail, connector_id: systemId.value || detail.connector_id };
  if (pendingImport?.sid === detail.id) {
    const { message } = pendingImport;
    pendingImport = undefined;
    void nextTick(() => {
      if (sid.value === detail.id) void pane.value?.relayWork(message);
    });
  }
}

function topic(item?: StudioSessionItem) {
  const current = item?.id === sid.value;
  const text = item?.first_message || (current && firstUser.value?.body.text);
  if (text) return text.trim().replace(/\s+/g, " ").slice(0, 80);
  return t(item?.has_uploads || (current && session.value?.files?.length) ? "connector.author.filesOnly" : "chat.newChat");
}

async function action(fn: () => Promise<unknown>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await fn();
  } catch (e) {
    error.value = formatErr(e);
  } finally {
    busy.value = false;
  }
}

watch(
  () => route.fullPath,
  async () => {
    const gen = ++generation;
    if (systemId.value && session.value) lastViewed.set(systemId.value, session.value.id);
    if (pendingImport?.sid !== sid.value) pendingImport = undefined;
    session.value = undefined;
    historyOpen.value = false;
    importOpen.value = false;
    importRaw.value = "";
    browser.value = false;
    highlight.value = "";
    error.value = "";
    mobileWorkspace.value = false;
    try {
      await lists();
      if (gen !== generation) return;
      const requested = String(route.query.connector || "").trim();
      const target = systems.value.find((s) => s.slug === requested)?.id || requested;
      if (!sid.value || (target && recent.value.find((s) => s.id === sid.value)?.connector_id !== target)) {
        await openEntry({ connector: target, new: route.query.new }, true);
        return;
      }
      const detail = await request<ChatSessionDetail>(base + "/" + encodeURIComponent(sid.value));
      if (gen === generation) session.value = detail;
    } catch (e) {
      if (gen === generation) error.value = formatErr(e);
    }
  },
  { immediate: true },
);

async function systemSaved(id: string, message = "") {
  const current = sid.value;
  if (!id || (systemId.value && systemId.value !== id)) {
    await lists();
    if (current === sid.value) await openEntry(id ? { connector: id } : { new: 1 }, false, message);
    return;
  }
  if (!systemId.value) {
    const detail = await request<ChatSessionDetail>(base + "/" + encodeURIComponent(current), {
      method: "PATCH",
      body: JSON.stringify({ connector: id }),
    });
    if (current !== sid.value) return;
    session.value = detail;
  }
  await lists();
  if (current === sid.value && message) {
    revision.value++;
    void pane.value?.relayWork(message);
  }
}

async function changed(name: string, args: Record<string, unknown>) {
  const requestId = ++changeRequest;
  const current = sid.value;
  try {
    const detail = await request<ChatSessionDetail>(base + "/" + encodeURIComponent(current));
    if (current !== sid.value || requestId !== changeRequest) return;
    sessionUpdated(detail);
    await lists();
    if (current !== sid.value || requestId !== changeRequest) return;
    if (args.connector_slug && args.connector_slug !== system.value?.slug) return;
    revision.value++;
    highlight.value = ["SaveConnectorCapability", "TestConnectorCapability"].includes(name) ? String(args.name || "") : "";
  } catch (e) {
    if (current === sid.value && requestId === changeRequest) error.value = formatErr(e);
  }
}

async function toggleSandbox(on: boolean) {
  const current = sid.value;
  const detail = await api.setSessionFlags(current, { builder_sandbox: on });
  if (current === sid.value) {
    session.value = detail;
    if (!on) browser.value = false;
  }
}

async function openBrowser() {
  if (!session.value?.builder_sandbox) await toggleSandbox(true);
  browser.value = true;
  mobileWorkspace.value = true;
}
</script>

<template>
  <main v-if="ready && session" class="connector-studio" @keydown.esc="historyOpen = false" :class="{ wide, 'show-workspace': mobileWorkspace }" :style="studioGridStyle">
    <div class="mobile-switch">
      <RouterLink class="back-link" to="/admin/connectors"><NavIcon name="arrow-left" :size="14" /><span>{{ t("connector.author.back") }}</span></RouterLink>
      <strong class="mobile-title">{{ system?.name || t(systemId ? "connector.author.removedSystem" : "connector.author.newSystem") }}</strong>
      <button
        class="btn ghost compact"
        type="button"
        :aria-pressed="browser && mobileWorkspace"
        @click="browser ? (browser = false) : action(openBrowser)"
      >
        {{ browser ? t("connector.author.workspace") : t("studio.shell.browserTab") }}
      </button>
      <button class="btn compact" type="button" @click="mobileWorkspace = !mobileWorkspace; if (!mobileWorkspace) browser = false">
        {{ mobileWorkspace ? t("studio.shell.chatTab") : t("connector.author.workspace") }}
      </button>
    </div>

    <SessionPane
      :key="sid"
      ref="pane"
      :session-id="sid"
      studio
      connector-studio
      @updated="sessionUpdated"
      @connector-changed="changed"
      @workbench="browser = false"
      @browser="action(openBrowser)"
      @handoff="action(openBrowser)"
    >
      <template #studio-head>
        <div class="studio-head">
          <RouterLink class="back-link" to="/admin/connectors"><NavIcon name="arrow-left" :size="14" /><span>{{ t("connector.author.back") }}</span></RouterLink>
          <div class="studio-head-actions">
            <button
              class="btn soft compact"
              type="button"
              :disabled="busy"
              @click="importOpen = true; importError = ''"
            >
              {{ t("connector.author.quickImportBtn") }}
            </button>
            <button
              class="btn ghost compact"
              type="button"
              :class="{ on: sandboxOn }"
              :aria-pressed="sandboxOn"
              :disabled="busy"
              :title="sandboxOn ? t('studio.shell.sandboxOnTitle') : t('studio.shell.sandboxOffTitle')"
              @click="action(() => toggleSandbox(!sandboxOn))"
            >
              {{ sandboxOn ? t("studio.shell.sandboxOn") : t("studio.shell.sandboxOff") }}
            </button>
            <button
              class="btn ghost compact"
              type="button"
              :class="{ on: browser }"
              :aria-pressed="browser"
              :disabled="busy"
              @click="browser ? (browser = false) : action(openBrowser)"
            >
              {{ browser ? t("connector.author.workspace") : t("studio.shell.browserTab") }}
            </button>
          </div>
        </div>
        <div class="cs-switcher">
          <label class="cs-system">
            <span>{{ t("connector.author.currentSystem") }}</span>
            <select :value="systemId" :disabled="busy" :title="system?.name" @change="selectSystem">
              <option v-if="systemId && !system" :value="systemId" disabled>{{ t("connector.author.removedSystem") }}</option>
              <option v-for="s in systems" :key="s.id" :value="s.id">{{ s.name }}</option>
              <option value="">＋ {{ t("connector.author.newSystem") }}</option>
            </select>
          </label>
          <div class="cs-actions">
            <button
              v-if="systemId || history.length > 1 || !emptyChat"
              class="btn ghost compact"
              type="button"
              :disabled="busy"
              :aria-expanded="historyOpen"
              aria-controls="cs-history"
              @click="historyOpen = !historyOpen"
            >
              <NavIcon name="history" :size="15" />{{ t("connector.author.sessions") }}
            </button>
            <button
              v-if="system || (!systemId && !emptyChat)"
              class="btn primary compact"
              type="button"
              :disabled="busy || emptyChat"
              @click="action(newChat)"
            >
              <NavIcon name="plus" :size="14" />{{ t("chat.newChat") }}
            </button>
          </div>
        </div>
        <div v-if="historyOpen" id="cs-history" class="cs-history" :aria-label="t('connector.author.sessions')" role="group">
          <button
            v-for="item in history" :key="item.id" type="button"
            :aria-current="item.id === sid ? 'true' : undefined"
            :disabled="busy" @click="go(item.id)"
          >
            <span :title="topic(item)">{{ topic(item) }}</span>
            <time :datetime="item.updated_at">{{ formatShortTime(item.updated_at) }}</time>
          </button>
        </div>
        <div v-else-if="!emptyChat" class="cs-topic">
          <strong :title="topic(activeChat)">{{ topic(activeChat) }}</strong>
          <time :datetime="session.updated_at">{{ formatShortTime(session.updated_at) }}</time>
        </div>
      </template>

      <template #quick-prompts="{ busy: running }">
        <div v-if="!firstUser && !activeChat?.has_user_messages" class="quick-prompts">
          <button type="button" class="quick-import-btn" :disabled="running" @click="importOpen = true; importError = ''">
            <NavIcon name="zap" :size="12" />{{ t("connector.author.quickImportBtn") }}
          </button>
          <button
            v-for="[k, p] in quick"
            :key="k"
            type="button"
            :disabled="running"
            @click="
              pane?.mention(t(`connector.author.${p}`));
              if (k === 'startWeb') action(openBrowser);
            "
          >
            {{ t(`connector.author.${k}`) }}
          </button>
        </div>
      </template>
    </SessionPane>

    <div
      class="pane-resizer studio-resizer"
      :title="t('connector.author.resizerTitle')"
      @mousedown="startStudioResize"
      @dblclick="resetStudioWidth"
    />

    <div class="studio-stage">
      <div v-if="error" role="alert" class="error cs-error">{{ error }}</div>
      <div v-show="!browser" class="cs-workspace-scroll">
        <EnterpriseConnectors
          embedded
          :focus-id="session.connector_id"
          :revision="revision"
          :highlight="highlight"
          @focus="(id) => action(() => systemSaved(id))"
        />
      </div>
      <div v-if="browser" class="studio-browser">
        <div class="studio-browser-toolbar">
          <button class="btn ghost compact back-btn" type="button" @click="browser = false"><NavIcon name="arrow-left" :size="14" /><span>{{ t("connector.author.backToWorkspace") }}</span></button>
          <strong>{{ t("studio.shell.browserTitle") }}</strong>
          <button class="btn ghost compact" type="button" @click="wide = !wide; chatWidth = 0">
            {{ wide ? t("studio.shell.standardSize") : t("studio.shell.expandSize") }}
          </button>
        </div>
        <BrowserPane embedded :status="session.browser" @close="browser = false" />
      </div>
    </div>
  </main>

  <div v-else class="empty cs-empty-state">
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-else class="muted">{{ t("connector.author.openingStudio") }}</p>
    <RouterLink v-if="error" class="btn ghost back-btn" to="/admin/connectors"><NavIcon name="arrow-left" :size="14" /><span>{{ t("connector.author.back") }}</span></RouterLink>
  </div>

  <DetailDrawer
    v-if="importOpen"
    :title="t('connector.author.quickImportTitle')"
    :subtitle="t('connector.author.quickImportSub')"
    @close="!importBusy && (importOpen = false)"
  >
    <p class="muted import-hint">{{ t("connector.author.quickImportHint") }}</p>
    <label class="field">
      {{ t("connector.author.quickImportInput") }}
      <textarea
        v-model="importRaw"
        class="import-area"
        rows="9"
        spellcheck="false"
        :placeholder="t('connector.author.quickImportPlaceholder')"
      />
    </label>
    <p v-if="parsedImport.error" class="error" role="alert">{{ parsedImport.error }}</p>
    <div v-if="parsedImport.data" class="import-preview">
      <div class="import-preview-head">
        <strong>{{ parsedImport.data.kind === "mcp" ? t("connector.author.importKindMcp") : t("connector.author.importKindCurl") }}</strong>
        <code>{{ parsedImport.data.slug }}</code>
      </div>
      <p v-if="parsedImport.data.url" class="import-url"><code>{{ parsedImport.data.url }}</code></p>
      <p v-if="parsedImport.data.credentialFields.length" class="import-secret-note">
        <NavIcon name="lock" :size="13" />{{ t("connector.author.importSecretVault", { fields: parsedImport.data.credentialFields.join(", ") }) }}
      </p>
      <p v-if="parsedImport.data.kind === 'mcp' && parsedImport.data.authSchema.some((a) => a.prefix)" class="muted import-prefix-note">
        {{ t("connector.author.importPrefixDetected") }}
      </p>
    </div>
    <template #footer>
      <p v-if="importError" class="error" role="alert">{{ importError }}</p>
      <button class="btn ghost" type="button" :disabled="importBusy" @click="importOpen = false">{{ t("admin.cancel") }}</button>
      <button
        class="btn primary"
        type="button"
        :disabled="importBusy || !parsedImport.data"
        @click="submitSafeImport"
      >
        {{ importBusy ? t("connector.author.importing") : t("connector.author.importSubmit") }}
      </button>
    </template>
  </DetailDrawer>
</template>

<style scoped>
.connector-studio {
  display: grid;
  grid-template-columns: minmax(300px, var(--studio-chat-width, 41%)) 8px minmax(0, 1fr);
  height: 100%;
  min-height: 0;
  overflow: hidden;
}
.connector-studio.wide {
  grid-template-columns: minmax(300px, var(--studio-chat-width, 29%)) 8px minmax(0, 1fr);
}
.connector-studio > :deep(.chat-pane) {
  min-width: 0;
  height: 100%;
}
.studio-stage {
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--paper, #f6f3ed);
  border-left: 1px solid var(--line);
}
.cs-workspace-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
}
.studio-browser {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.studio-stage :deep(.browser-pane) {
  min-height: 0;
  flex: 1;
  width: 100%;
}
.studio-head,
.studio-browser-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.studio-head-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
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
.back-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.back-link:hover {
  background: var(--paper, #f6f3ed);
  color: var(--ink);
}
.cs-switcher,
.cs-system,
.cs-actions,
.cs-actions button {
  display: flex;
  align-items: center;
  gap: 5px;
}
.cs-switcher,
.cs-system {
  min-width: 0;
  gap: 10px;
}
.cs-system {
  flex: 1;
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}
.cs-system select {
  min-width: 0;
  width: 100%;
  max-width: 22rem;
  height: 32px;
  padding-inline-start: 10px;
  font-size: 13px;
  font-weight: 600;
  text-overflow: ellipsis;
  border: 1px solid var(--line);
  border-radius: 8px;
  background-color: var(--card);
  color: var(--ink);
}
.cs-actions {
  flex-wrap: wrap;
  gap: 4px;
}
.cs-actions button {
  white-space: nowrap;
  min-height: 32px;
}
.cs-topic,
.cs-history {
  grid-column: 1/-1;
  order: 1;
  min-width: 0;
  border-top: 1px solid var(--line);
  padding-top: 7px;
  margin-top: 4px;
}
.cs-history {
  max-height: min(220px, 30dvh);
  overflow-y: auto;
  overscroll-behavior: contain;
}
.cs-topic,
.cs-history button {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 13px;
}
.cs-history button {
  text-align: left;
  width: 100%;
  padding: 8px 10px;
  border: none;
  background: transparent;
  color: var(--ink);
  border-radius: 7px;
}
.cs-history button:hover,
.cs-actions button[aria-expanded=true] {
  background: var(--surface-soft);
}
.cs-history button[aria-current] {
  font-weight: 600;
  background: var(--tint, #eee8dd);
}
.cs-history button[aria-current] span::before {
  content: "✓ ";
  color: var(--seal);
}
.cs-topic strong,
.cs-history button span {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.cs-topic time,
.cs-history time {
  flex: none;
  font-size: 11.5px;
  font-weight: 400;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
@container studio-chat (max-width: 680px) {
  .cs-switcher { display: contents; }
  .cs-system { grid-column: 1/-1; }
  .cs-system select { flex: 1; max-width: none; }
}
@container studio-chat (max-width: 400px) {
  .cs-actions button { padding-inline: 6px; }
  .cs-actions .nav-icon { display: none; }
  .cs-history button { flex-wrap: wrap; gap: 2px 10px; }
}
.studio-browser-toolbar {
  flex: 0 0 auto;
  padding: 10px 16px;
  border-bottom: 1px solid var(--line);
  background: #fff;
  font-size: 13px;
}
.studio-browser-toolbar strong {
  flex: 1;
  text-align: center;
}
.quick-prompts {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0 0 10px;
}
.quick-prompts button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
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
  background: var(--brand-soft, #f4e6d3);
  border-color: rgba(138, 75, 18, 0.35);
  color: var(--brand, #8a4b12);
}
.import-secret-note {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.cs-error {
  margin: 10px 16px 0;
}
.cs-empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  height: 100%;
  padding: 32px;
}
.import-hint {
  margin: 0 0 10px;
  font-size: 13px;
  line-height: 1.5;
}
.import-area {
  width: 100%;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px;
}
.import-preview {
  margin-top: 12px;
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid #e2d4be;
  background: #faf6ee;
  display: grid;
  gap: 6px;
}
.import-preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.import-url {
  margin: 0;
  word-break: break-all;
  font-size: 12px;
}
.import-secret-note {
  margin: 0;
  font-size: 12.5px;
  color: #7c4d12;
  font-weight: 500;
}
.import-prefix-note {
  margin: 0;
  font-size: 12px;
}
.mobile-switch {
  display: none;
}
@media (max-width: 850px) {
  .connector-studio,
  .connector-studio.wide {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto minmax(0, 1fr);
  }
  .mobile-switch {
    display: flex;
    align-items: center;
    gap: 6px;
    background: #faf7f2;
    padding: 6px 12px;
    border-bottom: 1px solid var(--line);
  }
  .mobile-title {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 13px;
  }
  .mobile-switch .btn,
  .mobile-switch .back-link {
    flex: 0 0 auto;
    white-space: nowrap;
  }
  .studio-head .back-link {
    display: none;
  }
  .connector-studio:not(.show-workspace) .studio-stage,
  .connector-studio.show-workspace > :deep(.chat-pane),
  .studio-resizer {
    display: none;
  }
}
</style>
