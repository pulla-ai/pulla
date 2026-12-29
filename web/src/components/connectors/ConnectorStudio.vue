<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, request, type ChatSessionDetail } from "../../api";
import { t } from "../../i18n";
import BrowserPane from "../BrowserPane.vue";
import DetailDrawer from "../DetailDrawer.vue";
import NavIcon from "../NavIcon.vue";
import SessionPane from "../SessionPane.vue";
import EnterpriseConnectors from "./EnterpriseConnectors.vue";
import type { System } from "../../connectors";
import { resolveStudioEntry, type StudioSessionItem } from "../../utils/connectorStudioEntry";
import { parseConnectorImport, type ParsedConnectorImport } from "../../utils/connectorImport";

const route = useRoute();
const router = useRouter();
const base = "/api/connectors/studio";

const sid = computed(() => String(route.params.sessionId || ""));
const recent = ref<StudioSessionItem[]>([]);
const systems = ref<Pick<System, "id" | "name">[]>([]);
const session = ref<ChatSessionDetail>();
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
  importBusy.value = true;
  importError.value = "";
  try {
    // 1. Reuse existing system by slug or create a new one, sending extracted secrets straight to the encrypted test slot.
    const catalog = await request<{ connectors: (Pick<System, "id" | "name"> & { slug?: string })[] }>("/api/connectors?catalog=1");
    const existing = catalog.connectors.find((s) => s.slug === parsed.slug);
    const sysPayload: Record<string, unknown> = {
      slug: parsed.slug,
      name: parsed.name,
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

    await focus(savedSystem.id);
    revision.value++;
    importOpen.value = false;
    importRaw.value = "";
    void pane.value?.relayWork(relayMsg);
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
  const targetPath = "/admin/connectors/studio/" + encodeURIComponent(id);
  return replace ? router.replace(targetPath) : router.push(targetPath);
}

async function create(target = "", replace = false) {
  const created = await request<ChatSessionDetail>(base, {
    method: "POST",
    body: JSON.stringify({ connector: target }),
  });
  return go(created.id, replace);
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
    session.value = undefined;
    browser.value = false;
    highlight.value = "";
    error.value = "";
    mobileWorkspace.value = false;
    try {
      await lists();
      if (gen !== generation) return;
      const target = String(route.query.connector || "");
      if (!sid.value) {
        const entry = resolveStudioEntry(recent.value, route.query);
        if (entry.kind === "open") await go(entry.sessionId, true);
        else await create(entry.connector, true);
      } else {
        const detail = await request<ChatSessionDetail>(base + "/" + encodeURIComponent(sid.value));
        if (gen === generation) {
          session.value = detail;
          if (target && detail.connector_id !== target) await focus(target);
        }
      }
    } catch (e) {
      if (gen === generation) error.value = formatErr(e);
    }
  },
  { immediate: true },
);

async function focus(id: string) {
  const current = sid.value;
  const detail = await request<ChatSessionDetail>(base + "/" + encodeURIComponent(current), {
    method: "PATCH",
    body: JSON.stringify({ connector: id }),
  });
  if (current === sid.value) {
    session.value = detail;
    await lists();
  }
}

async function changed(name: string, args: Record<string, unknown>) {
  const requestId = ++changeRequest;
  const current = sid.value;
  try {
    const detail = await request<ChatSessionDetail>(base + "/" + encodeURIComponent(current));
    if (current !== sid.value || requestId !== changeRequest) return;
    session.value = detail;
    revision.value++;
    highlight.value = ["SaveConnectorCapability", "TestConnectorCapability"].includes(name) ? String(args.name || "") : "";
    await lists();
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
  <main v-if="ready && session" class="connector-studio" :class="{ wide, 'show-workspace': mobileWorkspace }" :style="studioGridStyle">
    <div class="mobile-switch">
      <RouterLink class="back-link" to="/admin/connectors"><NavIcon name="arrow-left" :size="14" /><span>{{ t("connector.author.back") }}</span></RouterLink>
      <strong class="mobile-title">{{ session.title || t("connector.author.studio") }}</strong>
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
      @updated="
        (d) => {
          if (d.id === sid) session = d;
        }
      "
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
        <div class="cs-controls">
          <select
            class="cs-select"
            :aria-label="t('connector.author.sessions')"
            :value="sid"
            @change="go(($event.target as HTMLSelectElement).value)"
          >
            <option v-for="s in recent" :key="s.id" :value="s.id">{{ s.title }}</option>
          </select>
          <button class="btn ghost compact" type="button" :disabled="busy" @click="action(() => create())">
            + {{ t("connector.author.newSession") }}
          </button>
          <select
            class="cs-select cs-target"
            :aria-label="t('connector.author.target')"
            :value="session.connector_id || ''"
            @change="action(() => focus(($event.target as HTMLSelectElement).value))"
          >
            <option value="">{{ t("connector.author.choose") }}</option>
            <option v-for="s in systems" :key="s.id" :value="s.id">{{ s.name }}</option>
          </select>
        </div>
      </template>

      <template #quick-prompts="{ busy: running }">
        <div v-if="!session.messages?.some((m) => m.role === 'user')" class="quick-prompts">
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
          @focus="(id) => action(() => focus(id))"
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
.cs-controls {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin: 8px 0 2px;
}
.cs-select {
  flex: 1 1 120px;
  min-width: 0;
  max-width: 15rem;
  height: 32px;
  padding-inline-start: 10px;
  font-size: 12.5px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
  color: var(--ink);
}
.cs-select.cs-target {
  background-color: var(--paper, #faf7f2);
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
