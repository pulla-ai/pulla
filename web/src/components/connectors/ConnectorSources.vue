<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { request } from "../../api";
import { t } from "../../i18n";
import { capabilityForTool, type Capability, type ConnectorSource, type System } from "../../connectors";
import DetailDrawer from "../DetailDrawer.vue";
import ConfirmButton from "../ConfirmButton.vue";

const props = defineProps<{ system?: System; revision?: number }>();
const emit = defineEmits<{ close: []; wrap: [capability: Capability] }>();

const sources = ref<ConnectorSource[]>([]);
const localStdio = ref(false);
const editing = ref(false);
const saved = ref("");
const busy = ref(false);
const error = ref("");
const base = "/api/connectors/sources";

const blank = () => ({
  name: "",
  transport: "http",
  url: "",
  command: "",
  args: "",
  http: false,
  tls: false,
  slug: "",
  headers: [] as { key: string; value: string }[],
  auth: [] as { key: string; header: string; prefix: string }[],
});
const draft = ref(blank());

function formatErr(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

async function load() {
  const directory = await request<{ sources: ConnectorSource[]; local_stdio: boolean }>(base);
  sources.value = directory.sources;
  localStdio.value = directory.local_stdio;
}

watch(
  () => props.revision,
  () => load().catch((e) => (error.value = formatErr(e))),
);

function edit(source?: ConnectorSource) {
  const config = source?.config;
  saved.value = source?.name || "";
  error.value = "";
  draft.value = {
    name: saved.value,
    transport: source?.transport || "http",
    url: config?.url || "",
    command: config?.command || "",
    args: (config?.args || []).join("\n"),
    http: !!config?.allow_insecure_http,
    tls: !!config?.skip_tls_verify,
    slug: config?.connector_slug || "",
    headers: Object.entries(config?.headers || {}).map(([key, value]) => ({ key, value: String(value) })),
    auth: (source?.auth_schema || [])
      .filter((f) => !f.key.startsWith("header:"))
      .map((f) => ({ key: f.key, header: source?.transport === "stdio" ? f.env || f.key : f.header || "", prefix: f.prefix || "" })),
  };
  editing.value = true;
}

async function act(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await fn();
    await load();
  } catch (e) {
    error.value = formatErr(e);
  } finally {
    busy.value = false;
  }
}

function save(sync: boolean) {
  return act(async () => {
    const f = draft.value;
    const network = f.transport !== "stdio";
    const cleanHeaders = network
      ? Object.fromEntries(
          f.headers
            .map((h) => [h.key.trim(), h.value] as const)
            .filter(([k]) => Boolean(k)),
        )
      : {};
    const nonEmptyAuth = network || localStdio.value
      ? f.auth
          .map((item) => ({ key: item.key.trim(), header: item.header.trim(), prefix: item.prefix }))
          .filter((item) => item.key || item.header)
      : [];
    if (nonEmptyAuth.some((item) => !item.key || !item.header)) {
      throw new Error(t(network ? "connector.author.incompleteAuthRow" : "connector.envRequired"));
    }
    const posted = await request<ConnectorSource>(
      saved.value ? base + "/" + encodeURIComponent(saved.value) : base,
      {
        method: saved.value ? "PUT" : "POST",
        body: JSON.stringify({
          name: f.name,
          transport: f.transport,
          url: f.url,
          command: f.command,
          args: f.args
            .split("\n")
            .map((s) => s.trim())
            .filter(Boolean),
          allow_insecure_http: network && f.http,
          skip_tls_verify: network && f.tls,
          headers: cleanHeaders,
          auth_schema: network
            ? nonEmptyAuth.map((item) => ({ key: item.key, header: item.header, ...(item.prefix ? { prefix: item.prefix } : {}) }))
            : nonEmptyAuth.map((item) => ({ key: item.key, env: item.header })),
          connector_slug: nonEmptyAuth.length ? f.slug || props.system?.slug || "" : "",
          sync,
        }),
      },
    );
    saved.value = posted.name;
    editing.value = false;
  });
}

function resync(name: string) {
  return act(async () => {
    await request(base + "/" + encodeURIComponent(name), { method: "PUT", body: "{}" });
  });
}

onMounted(() => load().catch((e) => (error.value = formatErr(e))));
</script>

<template>
  <DetailDrawer :title="t('connector.author.sources')" :subtitle="system?.name" @close="!busy && emit('close')">
    <p v-if="error" class="error" role="alert">{{ error }}</p>

    <template v-if="editing">
      <div class="src-grid">
        <label class="field">
          {{ t("connector.fieldSlug") }}
          <input v-model.trim="draft.name" :disabled="!!saved" placeholder="erp-mcp" />
        </label>
        <label class="field">
          {{ t("connector.author.transport") }}
          <select v-model="draft.transport">
            <option value="http">Streamable HTTP</option>
            <option value="sse">SSE</option>
            <option value="stdio">Stdio</option>
          </select>
        </label>
      </div>

      <template v-if="draft.transport === 'stdio'">
        <label class="field">
          {{ t("connector.author.command") }}
          <input v-model="draft.command" placeholder="uvx / npx / python3" />
        </label>
        <label class="field">
          {{ t("connector.author.args") }}
          <textarea v-model="draft.args" rows="3" spellcheck="false" />
        </label>
      </template>

      <template v-else>
        <label class="field">
          {{ t("connector.author.endpoint") }}
          <input v-model.trim="draft.url" type="url" placeholder="https://api.example.com/mcp" />
        </label>

        <div class="policy-box">
          <label class="check-row">
            <input v-model="draft.http" type="checkbox" />
            <span>{{ t("connector.author.http") }}</span>
          </label>
          <label class="check-row">
            <input v-model="draft.tls" type="checkbox" />
            <span>{{ t("connector.author.tls") }}</span>
          </label>
        </div>

        <p class="muted src-hint">{{ t("connector.author.safeHeaders") }}</p>

        <div class="src-section">
          <div class="src-section-head">
            <h3>{{ t("connector.author.headers") }}</h3>
            <button class="btn ghost compact" type="button" @click="draft.headers.push({ key: '', value: '' })">
              + {{ t("connector.author.add") }}
            </button>
          </div>
          <div v-for="(h, i) in draft.headers" :key="i" class="mapping">
            <input v-model.trim="h.key" :placeholder="t('connector.author.header')" :aria-label="t('connector.author.header')" />
            <input v-model="h.value" :placeholder="t('connector.author.value')" :aria-label="t('connector.author.value')" />
            <button class="btn ghost compact" type="button" @click="draft.headers.splice(i, 1)">{{ t("admin.remove") }}</button>
          </div>
        </div>

      </template>
        <div v-if="draft.transport !== 'stdio' || localStdio" class="src-section">
          <div class="src-section-head">
            <h3>{{ t(draft.transport === "stdio" ? "connector.envMapping" : "connector.author.mapping") }}</h3>
            <button class="btn ghost compact" type="button" @click="draft.auth.push({ key: '', header: '', prefix: '' })">
              + {{ t("connector.author.add") }}
            </button>
          </div>
          <label v-if="draft.auth.length" class="field">
            {{ t("connector.author.target") }}
            <input v-model.trim="draft.slug" :placeholder="system?.slug" />
          </label>
          <div v-for="(f, i) in draft.auth" :key="i" class="mapping" :class="{ 'mapping-prefix': draft.transport !== 'stdio' }">
            <input
              v-model.trim="f.key"
              :placeholder="t('connector.author.credKey')"
              :aria-label="t('connector.author.credKey')"
              list="connector-cred-fields"
            />
            <input
              v-model.trim="f.header"
              :placeholder="t(draft.transport === 'stdio' ? 'connector.envName' : 'connector.author.header')"
              :aria-label="t(draft.transport === 'stdio' ? 'connector.envName' : 'connector.author.header')"
            />
            <input
              v-if="draft.transport !== 'stdio'"
              v-model="f.prefix"
              :placeholder="t('connector.author.prefixPlaceholder')"
              :aria-label="t('connector.author.prefixPlaceholder')"
            />
            <button class="btn ghost compact" type="button" @click="draft.auth.splice(i, 1)">{{ t("admin.remove") }}</button>
          </div>
          <datalist id="connector-cred-fields">
            <option v-for="k in [...(system?.credential_fields || []), ...(system?.personal_credential_fields || [])]" :key="k">
              {{ k }}
            </option>
          </datalist>
        </div>
    </template>

    <template v-else>
      <div class="src-top-bar">
        <button class="btn primary sm" type="button" @click="edit()">+ {{ t("connector.author.newSource") }}</button>
      </div>
      <div v-if="!sources.length" class="src-empty-card">
        <p class="muted">{{ t("connector.author.sourceEmpty") }}</p>
      </div>
      <section v-for="s in sources" :key="s.name" class="source-card">
        <div class="source-head">
          <div class="source-meta">
            <div class="source-title-row">
              <h3>{{ s.title }}</h3>
              <span class="tag">{{ s.transport.toUpperCase() }}</span>
              <span v-if="s.config.allow_insecure_http" class="pill warn-pill">HTTP</span>
              <span v-if="s.config.skip_tls_verify" class="pill warn-pill">No TLS Verify</span>
            </div>
            <small class="source-endpoint">{{ s.config.url || s.config.command }}</small>
          </div>
          <div class="toolbar">
            <button class="btn soft compact" type="button" :disabled="busy" @click="resync(s.name)">
              {{ t("connector.author.sync") }}
            </button>
            <button class="btn ghost compact" type="button" @click="edit(s)">{{ t("admin.edit") }}</button>
            <ConfirmButton
              btn-class="btn ghost danger compact"
              :message="t('connector.author.removeSource')"
              :label="t('admin.delete')"
              :confirm-text="t('admin.confirmDelete')"
              :cancel-text="t('admin.cancel')"
              @confirm="
                act(async () => {
                  await request(base + '/' + encodeURIComponent(s.name), { method: 'DELETE' });
                })
              "
            />
          </div>
        </div>

        <p v-if="!s.tools.length" class="muted src-no-tools">{{ t("connector.author.noTools") }}</p>
        <div v-else class="source-tools">
          <article v-for="tool in s.tools" :key="tool.name" class="tool-row">
            <details class="tool-details">
              <summary>
                <strong class="tool-name">{{ tool.name }}</strong>
                <span class="tool-kind-pill" :class="tool.readonly ? 'readonly' : 'write'">
                  {{ tool.readonly ? t("connector.author.read") : t("connector.author.write") }}
                </span>
              </summary>
              <p v-if="tool.description" class="muted tool-desc">{{ tool.description }}</p>
              <pre class="schema-pre">{{ JSON.stringify(tool.input_schema, null, 2) }}</pre>
            </details>
            <button
              class="btn soft compact"
              type="button"
              @click="system ? emit('wrap', capabilityForTool(s.name, tool)) : (error = t('connector.author.noTarget'))"
            >
              {{ t("connector.author.wrap") }}
            </button>
          </article>
        </div>
      </section>
    </template>

    <template v-if="editing" #footer>
      <div class="toolbar">
        <button class="btn ghost" type="button" :disabled="busy" @click="editing = false">{{ t("admin.cancel") }}</button>
        <button class="btn" type="button" :disabled="busy" @click="save(false)">{{ t("admin.save") }}</button>
        <button class="btn primary" type="button" :disabled="busy" @click="save(true)">{{ t("connector.author.sync") }}</button>
      </div>
    </template>
  </DetailDrawer>
</template>

<style scoped>
.src-top-bar {
  display: flex;
  justify-content: flex-start;
  margin-bottom: 14px;
}
.src-empty-card {
  padding: 20px;
  border: 1px dashed var(--line);
  border-radius: 12px;
  background: var(--paper, #faf7f2);
  text-align: center;
}
.src-empty-card p {
  margin: 0;
  font-size: 13px;
}
.src-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(210px, 100%), 1fr));
  gap: 0 14px;
}
.policy-box {
  margin: 12px 0;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--paper, #faf7f2);
  border: 1px solid var(--line);
  display: grid;
  gap: 8px;
}
.src-hint {
  margin: 0 0 14px;
  font-size: 12.5px;
  line-height: 1.5;
}
.src-section {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
}
.src-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}
.src-section-head h3 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
}
.mapping {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 8px 0;
}
.mapping input {
  min-width: 0;
  flex: 1;
}
.source-card {
  border: 1px solid var(--line);
  border-radius: 12px;
  background: #fff;
  padding: 14px 16px;
  margin-bottom: 12px;
}
.source-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.source-meta {
  min-width: 0;
  flex: 1 1 200px;
}
.source-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.source-title-row h3 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 600;
}
.source-endpoint {
  display: block;
  margin-top: 4px;
  color: var(--muted);
  font-size: 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  overflow-wrap: anywhere;
}
.warn-pill {
  background: #fbf1df;
  color: #8a4b12;
  border: 1px solid #e6c68f;
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
}
.src-no-tools {
  margin: 10px 0 0;
  font-size: 12.5px;
}
.source-tools {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid #f0ebe2;
  display: grid;
  gap: 8px;
}
.tool-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 9px;
  background: var(--paper, #faf7f2);
}
.tool-details {
  min-width: 0;
  flex: 1 1 auto;
}
.tool-details summary {
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 13px;
}
.tool-name {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px;
  overflow-wrap: anywhere;
}
.tool-kind-pill {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  font-weight: 500;
}
.tool-kind-pill.readonly {
  background: #e6f3eb;
  color: #246134;
}
.tool-kind-pill.write {
  background: #fbf1df;
  color: #8a4b12;
}
.tool-desc {
  margin: 6px 0;
  font-size: 12px;
  line-height: 1.5;
}
.schema-pre {
  margin: 6px 0 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid var(--line);
  font-size: 11.5px;
  line-height: 1.45;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.toolbar {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
</style>
