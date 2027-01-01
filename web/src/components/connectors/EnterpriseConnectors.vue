<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { onBeforeRouteLeave, useRoute } from "vue-router";
import RequestPreview from "./RequestPreview.vue";
import { request } from "../../api";
import { post } from "../../workApi";
import { capabilityForTool, defaultValues, drivers, path, type Capability, type ConnectorSource, type Directory, type SourceTool, type System } from "../../connectors";
import { t } from "../../i18n";
import DetailDrawer from "../DetailDrawer.vue";
import ConfirmButton from "../ConfirmButton.vue";
import CapabilityEditor from "./CapabilityEditor.vue";
import ParameterInput from "./ParameterInput.vue";
import ConnectorSources from "./ConnectorSources.vue";
import NavIcon from "../NavIcon.vue";

const props = defineProps<{ embedded?: boolean; focusId?: string | null; revision?: number; highlight?: string }>();
const emit = defineEmits<{ focus: [id: string] }>();

const sourcesOpen = ref(false);
const allSources = ref<ConnectorSource[]>([]);
const sourceSearch = ref("");
const sourceFilter = ref<"" | "ro" | "wr">("");
const selectedTools = ref<Record<string, string[]>>({});
const sourceBusy = ref(false);
const sourceNotice = ref("");
const seed = ref<Capability>();
const hostsEdited = ref(false);

async function loadLinkedSources() {
  try {
    const res = await request<{ sources: ConnectorSource[] }>("/api/connectors/sources");
    allSources.value = res.sources || [];
  } catch {
    allSources.value = [];
  }
}

const linkedSources = computed(() => {
  const slug = system.value?.slug;
  if (!slug) return [];
  return allSources.value.filter(
    (s) => s.config?.connector_slug === slug || s.name === slug,
  );
});

function filteredSourceTools(source: ConnectorSource): SourceTool[] {
  const q = sourceSearch.value.trim().toLowerCase();
  return (source.tools || []).filter((tool) => {
    if (sourceFilter.value === "ro" && !tool.readonly) return false;
    if (sourceFilter.value === "wr" && tool.readonly) return false;
    if (!q) return true;
    return `${tool.name} ${tool.description || ""}`.toLowerCase().includes(q);
  });
}

function isToolSelected(sourceName: string, toolName: string): boolean {
  return (selectedTools.value[sourceName] || []).includes(toolName);
}

function toggleToolSelect(sourceName: string, toolName: string) {
  const list = [...(selectedTools.value[sourceName] || [])];
  const idx = list.indexOf(toolName);
  if (idx >= 0) list.splice(idx, 1);
  else list.push(toolName);
  selectedTools.value = { ...selectedTools.value, [sourceName]: list };
}

async function toggleToolReadonly(source: ConnectorSource, tool: SourceTool) {
  if (sourceBusy.value) return;
  sourceBusy.value = true;
  sourceNotice.value = "";
  error.value = "";
  try {
    const body = tool.readonly
      ? { write_tools: [tool.name], sync: false }
      : { readonly_tools: [tool.name], sync: false };
    await request("/api/connectors/sources/" + encodeURIComponent(source.name), {
      method: "PUT",
      body: JSON.stringify(body),
    });
    await loadLinkedSources();
  } catch (e) {
    error.value = formatErr(e);
  } finally {
    sourceBusy.value = false;
  }
}

async function resyncSource(name: string) {
  if (sourceBusy.value) return;
  sourceBusy.value = true;
  sourceNotice.value = "";
  error.value = "";
  try {
    await request("/api/connectors/sources/" + encodeURIComponent(name), { method: "PUT", body: "{}" });
    await loadLinkedSources();
    sourceNotice.value = t("connector.author.syncDone");
  } catch (e) {
    error.value = formatErr(e);
  } finally {
    sourceBusy.value = false;
  }
}

async function publishSourceToPool(source: ConnectorSource) {
  if (sourceBusy.value) return;
  sourceBusy.value = true;
  sourceNotice.value = "";
  error.value = "";
  try {
    const published = await request<{ name: string }>("/api/connectors/sources/" + encodeURIComponent(source.name) + "/publish-pool", {
      method: "POST",
      body: "{}",
    });
    sourceNotice.value = t("connector.author.publishedToPool", { name: published.name });
  } catch (e) {
    error.value = formatErr(e);
  } finally {
    sourceBusy.value = false;
  }
}

async function batchWrapSelected(source: ConnectorSource) {
  if (!system.value || sourceBusy.value) return;
  const picked = new Set(selectedTools.value[source.name] || []);
  const caps = (source.tools || [])
    .filter((tool) => picked.has(tool.name))
    .map((tool) => capabilityForTool(source.name, tool));
  if (!caps.length) return;
  sourceBusy.value = true;
  sourceNotice.value = "";
  error.value = "";
  try {
    const res = await request<{ saved_count: number; failed_count: number }>(
      path(system.value.id) + "/capabilities/batch",
      {
        method: "POST",
        body: JSON.stringify({ capabilities: caps, test_readonly: false }),
      },
    );
    selectedTools.value = { ...selectedTools.value, [source.name]: [] };
    await refresh(system.value.id);
    sourceNotice.value = t("connector.author.batchWrapped", { saved: res.saved_count, failed: res.failed_count });
  } catch (e) {
    error.value = formatErr(e);
  } finally {
    sourceBusy.value = false;
  }
}

function formatErr(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function inferHosts() {
  if (hostsEdited.value && String(form.value.hosts).trim()) return;
  const hosts = new Set<string>();
  for (const url of [form.value.base_url_test, form.value.base_url_prod]) {
    try {
      if (url) hosts.add(new URL(url).hostname);
    } catch {
      /* An incomplete address is still being edited. */
    }
  }
  form.value.hosts = [...hosts].join(", ");
}

function wrap(cap: Capability) {
  seed.value = cap;
  edit.value = undefined;
  move.value = undefined;
  sourcesOpen.value = false;
  open("cap");
}

const route = useRoute();
const page = ref(0);
let fetchId = 0;
const directory = ref<Directory>({ connectors: [], ungrouped: [] });
const selected = ref("");
const system = ref<System>();
const search = ref("");
const filter = ref("");
const drawer = ref("");
const error = ref("");
const formError = ref("");
const busy = ref(false);
const loading = ref(true);
const edit = ref<Capability>();
const move = ref<Capability>();
const moveTarget = ref("");
const form = ref<Record<string, any>>({});
const secret = ref<Record<string, Record<string, string>>>({ test: {}, prod: {} });
const sample = ref<Record<string, any>>({});
const result = ref<any>();
const receipt = ref<HTMLElement>();
const recheckNotice = ref("");
const testSummary = computed(() => {
  const value = result.value;
  if (!value) return "";
  const id = [value.http_status != null && "HTTP " + value.http_status, value.request_id].filter(Boolean).join(" · ");
  const label = t(!value.ok ? "connector.testFailed" : value.passed ? "connector.testPassed" : "connector.protocolFailed");
  return id ? label + " · " + id : label;
});
const testHandoff = computed(() => {
  if (!result.value?.passed || result.value.tested_at || !edit.value) return "";
  const matches = (result.value.visible_bindings || []).map((b: { title: string; step: string }) => b.title + " / " + b.step);
  return [system.value?.name, edit.value.title || edit.value.name, t("work.stage.testOnly"),
    matches.length ? matches.join(" · ") : t("work.stage.notBound")].filter(Boolean).join(" · ");
});
const copyStatus = ref("");
watch(testHandoff, () => { copyStatus.value = ""; });
async function copyTestHandoff() {
  try {
    await navigator.clipboard.writeText(testHandoff.value);
    copyStatus.value = t("work.stage.copied");
  } catch { copyStatus.value = t("work.stage.copyManually"); }
}
const preview = ref<Record<string, any>>();
const file = ref<File>();

const environments = computed(() => [
  { key: "test", label: t("connector.envTest"), url: "base_url_test" },
  { key: "prod", label: t("connector.envProd"), url: "base_url_prod" },
] as const);

const filterTabs = computed(() => [
  ["", t("admin.all")],
  ["capture", t("connector.kindCapture")],
  ["action", t("connector.kindAction")],
] as const);

const matches = computed(() => directory.value.connectors);
const capabilities = computed(() =>
  (system.value?.capabilities || []).filter((item) => !filter.value || item.kind === filter.value),
);

function capabilityTargetSummary(cap: Capability): string {
  const spec = cap.spec || {};
  if (cap.driver === "mcp_sealed") {
    const tool = spec.capture || spec.execute || "";
    const main = [spec.service, tool].filter(Boolean).join(".");
    return spec.reconcile ? `${main} / ${spec.reconcile}` : main;
  }
  if (cap.driver === "http_declarative") {
    const method = String(spec.method || (cap.kind === "capture" ? "GET" : "POST")).toUpperCase();
    const endpoint = spec.endpoint || spec.test?.capture || spec.test?.execute || "";
    return [method, endpoint].filter(Boolean).join(" ");
  }
  if (cap.driver === "python_isolated") {
    return t("connector.scriptTarget");
  }
  return "";
}
const commonSourceLines = computed(() =>
  system.value?.common_source ? system.value.common_source.split("\n").length : 0,
);

const blanks = () => ({
  name: "",
  slug: "",
  description: "",
  base_url_test: "",
  base_url_prod: "",
  credential_slot: "",
  hosts: "",
  fields: "",
  personalFields: "",
  allow_insecure_http: false,
  skip_tls_verify: false,
  common_source: "",
});
const names = (v: string) => v.split(/[\s,，]+/).filter(Boolean);

function open(which: string) {
  formError.value = "";
  drawer.value = which;
}
let savedForm = "";
function mayDiscard() {
  if (drawer.value !== "system") return true;
  const changed = savedForm !== JSON.stringify(form.value) ||
    Object.values(secret.value).some(values => Object.values(values).some(Boolean));
  return !changed || window.confirm(t("work.discardConnector"));
}
onBeforeRouteLeave(() => mayDiscard());

function close() {
  if (!busy.value && mayDiscard()) {
    drawer.value = "";
    secret.value = { test: {}, prod: {} };
  }
}

let selectSeq = 0;
async function select(id: string) {
  const seq = ++selectSeq;
  if (selected.value !== id) {
    system.value = undefined;
    filter.value = "";
  }
  selected.value = id;
  error.value = "";
  if (!id || id === "_ungrouped") return;
  try {
    const item = await request<System>(path(id));
    if (selected.value === id && seq === selectSeq) {
      system.value = item;
      const entry = directory.value.connectors.find(s => s.id === id);
      if (entry && item.capabilities) {
        entry.capability_count = item.capabilities.length;
        entry.verified_count = item.capabilities.filter(c => c.verified_at).length;
      }
    }
  } catch (e) {
    if (selected.value === id && seq === selectSeq) error.value = formatErr(e);
  }
}

async function refresh(id?: string) {
  const seq = ++fetchId;
  const params = new URLSearchParams({ q: search.value, offset: String(page.value * 20), limit: "20" });
  const list = await request<Directory>("/api/connectors?" + params);
  if (seq !== fetchId) return;
  directory.value = list;
  await select(
    props.embedded
      ? (id ?? props.focusId ?? "")
      : id || list.connectors[0]?.id || (list.ungrouped.length ? "_ungrouped" : ""),
  );
  await loadLinkedSources();
}

onMounted(async () => {
  try {
    await refresh(props.embedded ? props.focusId || "" : String(route.query.connector || ""));
    if (!props.embedded && route.query.connector && system.value) config(system.value);
  } catch (e) {
    error.value = formatErr(e);
  } finally {
    loading.value = false;
  }
});

watch(
  () => [props.focusId, props.revision],
  () => {
    if (props.embedded) refresh(props.focusId || "").catch((e) => (error.value = formatErr(e)));
  },
);
watch(search, () => {
  if (page.value) page.value = 0;
  else refresh().catch((e) => (error.value = formatErr(e)));
});
watch(page, () => refresh().catch((e) => (error.value = formatErr(e))));

async function run(fn: () => Promise<void>, inDrawer = true) {
  if (busy.value) return;
  busy.value = true;
  formError.value = "";
  error.value = "";
  try {
    await fn();
  } catch (e) {
    (inDrawer ? formError : error).value = formatErr(e);
  } finally {
    busy.value = false;
  }
}

function config(item?: System) {
  hostsEdited.value = !!item?.allowed_hosts.length;
  form.value = item
    ? {
        ...item,
        hosts: item.allowed_hosts.join(", "),
        fields: item.credential_fields.join(", "),
        personalFields: (item.personal_credential_fields || []).join(", "),
        allow_insecure_http: !!item.allow_insecure_http,
        skip_tls_verify: !!item.skip_tls_verify,
        common_source: item.common_source || "",
      }
    : blanks();
  secret.value = { test: {}, prod: {} };
  savedForm = JSON.stringify(form.value);
  open("system");
}

function saveSystem() {
  return run(async () => {
    const f = form.value;
    const saved = await request<System>(f.id ? path(f.id) : "/api/connectors", {
      method: f.id ? "PUT" : "POST",
      body: JSON.stringify({
        slug: f.slug,
        name: f.name,
        description: f.description,
        base_url_test: f.base_url_test,
        base_url_prod: f.base_url_prod,
        allowed_hosts: names(f.hosts),
        common_source: f.common_source || "",
        allow_insecure_http: !!f.allow_insecure_http,
        skip_tls_verify: !!f.skip_tls_verify,
        credential_slot: f.credential_slot,
        credential_fields: names(f.fields),
        personal_credential_fields: names(f.personalFields),
        ...(f.id && f.updated_at ? { expected_updated_at: f.updated_at } : {}),
      }),
    });
    form.value.id = saved.id;
    recheckNotice.value = "";
    for (const env of environments.value) {
      const values = Object.fromEntries(
        Object.entries(secret.value[env.key]).filter(([k, v]) => v && saved.credential_fields.includes(k)),
      );
      if (Object.keys(values).length) {
        const update = await request<{retest?: string[]; changed_keys: string[]}>("/api/work/credentials/" + env.key + "/" + saved.credential_slot, {
          method: "PUT",
          body: JSON.stringify(values),
        });
        if (update.retest?.length) recheckNotice.value = env.label + " · " + t("work.cred.retest", {
          fields: update.changed_keys.join(", "), names: update.retest.join(", "),
        });
      }
    }
    secret.value = { test: {}, prod: {} };
    drawer.value = "";
    await refresh(saved.id);
    emit("focus", saved.id);
  });
}

function editor(cap?: Capability) {
  seed.value = undefined;
  move.value = undefined;
  edit.value = cap;
  open("cap");
}
function trial(cap: Capability) {
  edit.value = cap;
  sample.value = defaultValues(cap.param_schema);
  result.value = undefined;
  open("test");
}
async function afterSave(cap: Capability, test: boolean) {
  drawer.value = "";
  move.value = undefined;
  await run(async () => {
    await refresh(selected.value);
    if (cap.warning) recheckNotice.value = cap.warning;
    if (test) trial(cap);
  }, false);
}
function previousTrial() {
  return run(async () => {
    const previous = await request<Record<string, any>>(path(selected.value, edit.value!.name) + "/test");
    result.value = previous;
  });
}
function doTrial() {
  return run(async () => {
    result.value = undefined;
    try {
      result.value = await post<Record<string, any>>(path(selected.value, edit.value!.name) + "/test", {
        parameters: sample.value,
      });
    } catch (err) {
      result.value = err;
      formError.value = "";
    }
    await refresh(selected.value);
  });
}
function remove(name?: string) {
  return run(async () => {
    await request(path(selected.value, name), { method: "DELETE" });
    await refresh(name ? selected.value : "");
    if (props.embedded && !name) emit("focus", "");
  }, false);
}
function inspectPack(confirm = false) {
  return run(async () => {
    if (!file.value) throw new Error(t("connector.errSelectPackage"));
    const data = new FormData();
    data.append("file", file.value);
    data.append("confirm", String(confirm));
    const res = await request<Record<string, any>>("/api/connectors/import", { method: "POST", body: data });
    if (!confirm) preview.value = res;
    else {
      drawer.value = "";
      await refresh(res.id);
    }
  });
}
function selectPack(event: Event) {
  file.value = (event.currentTarget as HTMLInputElement).files?.[0];
  preview.value = undefined;
  if (file.value) void inspectPack();
}

const moveSystems = ref<Pick<System, "id" | "name">[]>([]);
async function chooseDestination(tool: Capability) {
  try {
    const catalog = await request<Directory>("/api/connectors?catalog=1");
    moveSystems.value = catalog.connectors;
    move.value = tool;
    moveTarget.value = catalog.connectors[0]?.id || "";
    open("move");
  } catch (e) {
    error.value = formatErr(e);
  }
}
async function startMove() {
  await select(moveTarget.value);
  if (!system.value || !move.value) return;
  const tool = move.value;
  edit.value = {
    ...tool,
    default_output_file: tool.default_output_file || (tool.kind === "capture" ? "snapshot.json" : "receipt.json"),
    param_schema: tool.param_schema.length
      ? tool.param_schema
      : (tool.spec.parameters || []).map((name: string) => ({ name, label: name, type: "string" })),
  };
  open("cap");
}

function isHighlighted(cap: Capability): boolean {
  if (!props.highlight || !system.value) return false;
  return cap.name === props.highlight || cap.name === system.value.slug + "." + props.highlight;
}

function health(s: System) {
  const missing = s.credential_fields.length && (!s.credentials.test.configured || !s.credentials.prod.configured);
  if (missing) return { label: t("connector.healthMissingCred"), color: "#a36618" };
  if (!s.verified_count) return { label: t("connector.healthUnverified"), color: "#817d76" };
  return { label: t("connector.healthVerified", { count: s.verified_count }), color: "#267247" };
}
function credentialText(s: System, env: string) {
  const info = s.credentials[env];
  return info.configured
    ? t("connector.credConfigured", { keys: info.keys.join(t("admin.listSep")) })
    : !s.credential_fields.length
      ? t("connector.credNotNeeded")
      : t("connector.credPending");
}
</script>

<template>
  <main class="page connectors-page" :class="{ embedded }">
    <header class="page-head">
      <div>
        <h1 class="title">{{ embedded ? t("connector.author.workspace") : t("connector.title") }}</h1>
      </div>
      <div class="toolbar">
        <button class="btn ghost sm" type="button" @click="sourcesOpen = true">{{ t("connector.author.sources") }}</button>
        <button v-if="embedded && !focusId" class="btn sm" type="button" @click="config()">{{ t("connector.author.manualCreate") }}</button>
        <RouterLink
          v-if="!embedded"
          class="btn primary sm"
          :to="{ path: '/admin/connectors/studio', query: { new: '1' } }"
        >
          ＋ {{ t("connector.author.newSystem") }}
        </RouterLink>
      </div>
    </header>

    <p v-if="recheckNotice" class="notice-bar" role="status">{{ recheckNotice }}</p>
    <p v-if="error" role="alert" class="error">{{ error }}</p>

    <div class="directory">
      <aside v-if="!embedded" class="card-block index">
        <div class="toolbar index-actions">
          <button class="btn sm index-new-btn" type="button" @click="config()">{{ t("connector.newBtn") }}</button>
          <button
            class="btn sm icon-btn index-import-btn"
            type="button"
            :title="t('connector.importBtn')"
            :aria-label="t('connector.importBtn')"
            @click="file = undefined; preview = undefined; open('import')"
          >
            <NavIcon name="upload" :size="15" />
          </button>
        </div>
        <label class="field index-search">
          <input v-model="search" type="search" :aria-label="t('connector.searchAria')" :placeholder="t('connector.searchPlaceholder')" />
        </label>
        <div class="index-list">
          <button v-for="s in matches" :key="s.id" class="system" type="button" :aria-pressed="selected === s.id" @click="select(s.id)">
            <span>
              <strong>{{ s.name }} </strong>
              <small v-if="s.matches?.length">{{ s.matches.join(" · ") }}</small>
              <small>{{ t("connector.capCount", { count: s.capability_count ?? 0 }) }}</small>
            </span>
            <small class="muted conn-health"><span class="conn-dot" :style="{ backgroundColor: health(s).color }" aria-hidden="true" /><span>{{ health(s).label }}</span></small>
          </button>
          <button
            v-if="directory.ungrouped.length"
            class="system"
            type="button"
            :aria-pressed="selected === '_ungrouped'"
            @click="select('_ungrouped')"
          >
            <span>{{ t("connector.ungrouped") }} <small>{{ directory.ungrouped.length }}</small></span>
          </button>
          <p v-if="search && !matches.length" class="muted">{{ t("connector.noMatch") }}</p>
        </div>
        <div v-if="page || directory.more" class="toolbar index-pager">
          <button class="btn compact" type="button" :disabled="!page" @click="page--">{{ t("admin.prevPage") }}</button>
          <span>{{ t("connector.totalCount", { count: directory.total ?? 0 }) }}</span>
          <button class="btn compact" type="button" :disabled="!directory.more" @click="page++">{{ t("admin.nextPage") }}</button>
        </div>
      </aside>

      <section v-if="selected === '_ungrouped'" class="card-block">
        <h2>{{ t("connector.ungrouped") }}</h2>
        <article v-for="tItem in directory.ungrouped" :key="tItem.name" class="item">
          <div>
            <strong>{{ tItem.title }}</strong>
            <small>{{ tItem.name }}</small>
          </div>
          <button class="btn sm" type="button" @click="chooseDestination(tItem)">{{ t("connector.moveToConnector") }}</button>
        </article>
      </section>

      <section v-else-if="system" class="card-block workspace">
        <header class="heading sys-head">
          <div class="sys-head-info">
            <h2>{{ system.name }}</h2>
            <p v-if="system.description" class="muted sys-desc">{{ system.description }}</p>
          </div>
          <div class="toolbar sys-head-actions">
            <RouterLink
              v-if="!embedded"
              class="btn soft sm sys-studio-btn"
              :to="{ path: '/admin/connectors/studio', query: { connector: system.id } }"
            >
              {{ t("connector.author.openChat") }}
            </RouterLink>
            <button
              class="btn sm sys-edit-btn"
              type="button"
              :title="t('connector.editSystemCreds')"
              :aria-label="t('connector.editSystemCreds')"
              @click="config(system)"
            >
              <NavIcon name="edit" :size="14" />
              <span class="btn-label">{{ t("connector.editSystemCreds") }}</span>
            </button>
            <details class="exports sys-more">
              <summary class="btn ghost icon-btn sm sys-more-btn" :title="t('chat.more')" :aria-label="t('chat.more')">
                <NavIcon name="more" :size="16" />
              </summary>
              <div class="export-menu">
                <small>{{ t("connector.exportWarning") }}</small>
                <a :href="path(system.id) + '/export'" download>{{ t("connector.exportJson") }}</a>
                <a :href="path(system.id) + '/export?format=zip'" download>{{ t("connector.exportZip") }}</a>
                <div class="export-menu-sep" />
                <ConfirmButton
                  btn-class="btn ghost danger sm export-delete-btn"
                  :label="t('admin.delete')"
                  :confirm-text="t('admin.confirmDelete')"
                  :cancel-text="t('admin.cancel')"
                  :message="t('connector.deleteSystemConfirm', { name: system.name })"
                  @confirm="remove()"
                />
              </div>
            </details>
          </div>
        </header>

        <details class="env">
          <summary>
            {{
              t("connector.envSummary", {
                count: system.allowed_hosts.length,
                test: credentialText(system, "test"),
                prod: credentialText(system, "prod"),
              })
            }}
          </summary>
          <div class="env-body">
            <p v-for="e in environments" :key="e.key">
              <span class="env-label">{{ t("connector.envUrlLabel", { env: e.label }) }}</span>
              <code>{{ system[e.url] || t("connector.perCapConfig") }}</code>
            </p>
            <p>
              <span class="env-label">{{ t("connector.allowedHosts") }}</span>
              <span>{{ system.allowed_hosts.join(t("admin.listSep")) || t("connector.notConfigured") }}</span>
            </p>
            <div class="policy-pills">
              <span class="policy-pill" :class="{ warn: system.allow_insecure_http }">
                {{ system.allow_insecure_http ? t("connector.author.http") : t("connector.author.httpsStrict") }}
              </span>
              <span v-if="system.skip_tls_verify" class="policy-pill warn">
                {{ t("connector.author.tls") }}
              </span>
              <span v-if="commonSourceLines" class="policy-pill">
                {{ t("connector.author.commonLines", { count: commonSourceLines }) }}
              </span>
            </div>
            <details v-if="system.common_source" class="common-preview">
              <summary>{{ t("connector.author.common") }}</summary>
              <pre class="code-preview">{{ system.common_source }}</pre>
            </details>
          </div>
        </details>

        <section v-if="linkedSources.length" class="linked-sources">
          <div v-for="src in linkedSources" :key="src.name" class="linked-source-card">
            <div class="linked-source-head">
              <div>
                <strong>{{ t("connector.author.inlineSourceTitle", { name: src.title || src.name }) }}</strong>
                <span class="tag">{{ src.transport.toUpperCase() }}</span>
                <small class="muted">
                  {{
                    t("connector.author.inlineSourceCounts", {
                      total: src.tools.length,
                      ro: src.tools.filter((x) => x.readonly).length,
                      wr: src.tools.filter((x) => !x.readonly).length,
                    })
                  }}
                </small>
              </div>
              <div class="toolbar">
                <button class="btn soft compact" type="button" :disabled="sourceBusy" @click="resyncSource(src.name)">
                  {{ t("connector.author.sync") }}
                </button>
                <button class="btn ghost compact" type="button" :disabled="sourceBusy" @click="publishSourceToPool(src)">
                  {{ t("connector.author.publishPoolBtn") }}
                </button>
              </div>
            </div>
            <p v-if="sourceNotice" class="linked-source-notice">{{ sourceNotice }}</p>
            <details class="linked-source-tools" :open="src.tools.length > 0 && !capabilities.length">
              <summary>{{ t("connector.author.browseTools", { count: src.tools.length }) }}</summary>
              <div class="source-filter-bar">
                <input
                  v-model="sourceSearch"
                  type="search"
                  class="source-search"
                  :placeholder="t('connector.author.searchToolsPlaceholder')"
                />
                <div class="tabs compact-tabs">
                  <button type="button" class="tab" :class="{ active: sourceFilter === '' }" @click="sourceFilter = ''">{{ t("admin.all") }}</button>
                  <button type="button" class="tab" :class="{ active: sourceFilter === 'ro' }" @click="sourceFilter = 'ro'">{{ t("connector.kindCapture") }}</button>
                  <button type="button" class="tab" :class="{ active: sourceFilter === 'wr' }" @click="sourceFilter = 'wr'">{{ t("connector.kindAction") }}</button>
                </div>
                <button
                  v-if="(selectedTools[src.name] || []).length"
                  class="btn primary compact"
                  type="button"
                  :disabled="sourceBusy"
                  @click="batchWrapSelected(src)"
                >
                  {{ t("connector.author.batchWrapBtn", { count: (selectedTools[src.name] || []).length }) }}
                </button>
              </div>
              <div class="inline-tool-list">
                <div v-for="tool in filteredSourceTools(src)" :key="tool.name" class="inline-tool-row">
                  <label class="inline-tool-check">
                    <input
                      type="checkbox"
                      :checked="isToolSelected(src.name, tool.name)"
                      @change="toggleToolSelect(src.name, tool.name)"
                    />
                    <span class="inline-tool-meta">
                      <code>{{ tool.name }}</code>
                      <small v-if="tool.description" class="muted">{{ tool.description }}</small>
                    </span>
                  </label>
                  <div class="inline-tool-actions">
                    <button
                      type="button"
                      class="pill-toggle"
                      :class="{ ro: tool.readonly }"
                      :disabled="sourceBusy"
                      :title="t('connector.author.toggleReadonlyTitle')"
                      @click="toggleToolReadonly(src, tool)"
                    >
                      {{ tool.readonly ? t("connector.kindCapture") : t("connector.kindAction") }}
                    </button>
                    <button type="button" class="btn ghost compact" @click="wrap(capabilityForTool(src.name, tool))">
                      {{ t("connector.author.wrap") }}
                    </button>
                  </div>
                </div>
              </div>
            </details>
          </div>
        </section>

        <div class="heading cap-tabs-head">
          <div class="tabs">
            <button
              v-for="entry in filterTabs"
              :key="entry[0]"
              type="button"
              class="tab"
              :class="{ active: filter === entry[0] }"
              @click="filter = entry[0]"
            >
              {{ entry[1] }}
            </button>
          </div>
          <button class="btn primary sm" type="button" @click="editor()">{{ t("connector.addCapBtn") }}</button>
        </div>

        <article v-for="cap in capabilities" :key="cap.name" class="item" :class="{ changed: isHighlighted(cap) }">
          <div class="cap-info">
            <div class="cap-title-row">
              <strong>{{ cap.title }}</strong>
              <span class="protocol-badge" :class="'proto-' + cap.driver">{{ drivers[cap.driver] || cap.driver }}</span>
              <code v-if="capabilityTargetSummary(cap)" class="cap-target" :title="capabilityTargetSummary(cap)">{{ capabilityTargetSummary(cap) }}</code>
              <span v-if="isHighlighted(cap)" class="linked-badge">✓ {{ t("connector.author.linked") }}</span>
            </div>
            <small :class="cap.verified_at ? 'verified' : 'muted'">
              {{ cap.kind === "capture" ? t("connector.kindCapture") : t("connector.kindAction") }} ·
              {{ t(cap.verified_at ? "connector.verifiedClean" : cap.http_status != null ? "connector.notReusable" : "connector.unverified") }}
              <template v-if="cap.http_status != null"> · HTTP {{ cap.http_status }}</template>
            </small>
            <details class="cap-protocol-details">
              <summary>{{ t("connector.protocolDetails") }}</summary>
              <small class="muted">
                {{
                  t("connector.capMeta", {
                    kind: cap.kind === "capture" ? t("connector.kindCapture") : t("connector.kindAction"),
                    driver: drivers[cap.driver] || cap.driver,
                    count: cap.param_schema.length,
                  })
                }}<template v-if="cap.http_status != null"> · HTTP {{ cap.http_status }}</template>
              </small>
            </details>
          </div>
          <div class="toolbar">
            <button class="btn soft sm" type="button" @click="trial(cap)">{{ t("connector.testBtn") }}</button>
            <button class="btn ghost sm" type="button" @click="editor(cap)">{{ t("admin.edit") }}</button>
            <ConfirmButton
              :label="t('admin.delete')"
              :confirm-text="t('admin.confirmDelete')"
              :cancel-text="t('admin.cancel')"
              :message="t('connector.deleteCapConfirm', { title: cap.title })"
              @confirm="remove(cap.name)"
            />
          </div>
        </article>
        <p v-if="!capabilities.length" class="muted empty">
          {{
            filter === "action"
              ? t("connector.emptyCapsAction")
              : filter === "capture"
                ? t("connector.emptyCapsCapture")
                : t("connector.emptyCapsAll")
          }}
        </p>
      </section>

      <section v-else class="card-block empty-card empty">
        <p v-if="loading || selected">{{ t(loading ? "connector.loadingSystems" : "connector.loadingConnector") }}</p>
        <p v-else>{{ t(embedded ? "connector.author.emptyWorkspace" : "connector.emptyGuide") }}</p>
      </section>
    </div>

    <DetailDrawer
      v-if="drawer === 'system'"
      :title="form.id ? t('connector.editSystemCreds') : t('connector.newSystemTitle')"
      @close="close"
    >
      <div class="drawer-grid">
        <label class="field">
          {{ t("connector.fieldName") }}
          <input v-model="form.name" :placeholder="t('connector.fieldNamePlaceholder')" />
        </label>
        <label class="field">
          {{ t("connector.fieldSlug") }}
          <input v-model="form.slug" :disabled="!!form.id" :placeholder="t('connector.fieldSlugPlaceholder')" />
        </label>
      </div>
      <label class="field">
        {{ t("connector.fieldDesc") }}
        <input v-model="form.description" />
      </label>
      <label v-for="env in environments" :key="env.key" class="field">
        {{ t("connector.fieldBaseUrl", { env: env.label }) }}
        <input v-model="form['base_url_' + env.key]" placeholder="https://api.example.com" @blur="inferHosts" />
      </label>
      <label class="field">
        {{ t("connector.fieldHosts") }}
        <input v-model="form.hosts" :placeholder="t('connector.fieldHostsPlaceholder')" @input="hostsEdited = true" />
      </label>

      <div class="policy-box">
        <label class="check-row">
          <input v-model="form.allow_insecure_http" type="checkbox" />
          <span>{{ t("connector.author.http") }}</span>
        </label>
        <label class="check-row">
          <input v-model="form.skip_tls_verify" type="checkbox" />
          <span>{{ t("connector.author.tls") }}</span>
        </label>
      </div>

      <details class="disclosure-card" :open="Boolean(form.common_source)">
        <summary>{{ t("connector.author.common") }}</summary>
        <div class="disclosure-body">
          <label class="field">
            <span class="muted hint-text">{{ t("connector.author.retest") }}</span>
            <textarea v-model="form.common_source" class="code-area" rows="7" spellcheck="false" />
          </label>
        </div>
      </details>

      <details class="disclosure-card">
        <summary>{{ t("connector.author.advanced") }}</summary>
        <div class="disclosure-body">
          <label class="field">
            {{ t("connector.fieldCredSlot") }}
            <input v-model="form.credential_slot" :placeholder="form.slug || t('connector.fieldCredSlotPlaceholder')" />
          </label>
        </div>
      </details>

      <label class="field">
        {{ t("connector.fieldSharedCreds") }}
        <input v-model="form.fields" :placeholder="t('connector.fieldSharedCredsPlaceholder')" />
      </label>
      <label v-if="directory.personal_credentials" class="field">
        {{ t("connector.fieldPersonalCreds") }}
        <input v-model="form.personalFields" :placeholder="t('connector.fieldPersonalCredsPlaceholder')" />
        <small class="muted">{{ t("connector.fieldPersonalCredsHint") }}</small>
      </label>
      <fieldset v-for="env in environments" v-show="names(form.fields).length" :key="env.key">
        <legend>{{ t("connector.envCredLegend", { env: env.label }) }}</legend>
        <label v-for="key in names(form.fields)" :key="key" class="field">
          {{ key }}
          <input
            v-model="secret[env.key][key]"
            type="password"
            autocomplete="new-password"
            :placeholder="
              form.credentials?.[env.key]?.keys.includes(key)
                ? t('connector.credPlaceholderSet')
                : t('connector.credPlaceholderEmpty')
            "
          />
        </label>
      </fieldset>
      <template #footer>
        <p v-if="formError" class="error" role="alert">{{ formError }}</p>
        <button class="btn primary" type="button" :disabled="busy" @click="saveSystem">{{ t("connector.saveConfig") }}</button>
      </template>
    </DetailDrawer>

    <ConnectorSources v-if="sourcesOpen" :system="system" :revision="revision" @close="sourcesOpen = false; void loadLinkedSources()" @wrap="wrap" />

    <CapabilityEditor
      v-if="drawer === 'cap' && system"
      :system="system"
      :seed="seed"
      :existing="edit"
      :move-from="move?.name"
      @saved="afterSave"
      @close="close"
    />

    <DetailDrawer
      v-if="drawer === 'test' && edit"
      :title="t('connector.testDrawerTitle', { title: edit.title })"
      :subtitle="[system?.name, t('connector.testEnvSubtitle')].filter(Boolean).join(' · ')" wide
      @close="close"
    >
      <label v-for="f in edit.param_schema" :key="f.name" class="field">
        {{ f.label }}{{ f.required ? " *" : "" }}
        <small v-if="f.description" class="muted">{{ f.description }}</small>
        <ParameterInput v-model="sample[f.name]" :field="f" />
      </label>
      <p v-if="!edit.param_schema.length" class="muted">{{ t("connector.noParamsHint") }}</p>
      <button type="button" class="link-btn" :disabled="busy" @click="previousTrial">{{ t("connector.myLastTrial") }}</button>
      <div v-if="result" ref="receipt">
        <template v-if="result.tested_at">
          <p>{{ t("connector.myLastTrial") }} · {{ result.tested_at }}</p>
          <pre class="code-preview">{{ JSON.stringify(result.parameters, null, 2) }}</pre>
          <button v-if="edit.param_schema.length" type="button" class="link-btn" @click="sample = { ...result.parameters }">{{ t("connector.reuseParameters") }}</button>
        </template>
        <strong>{{ testSummary }}</strong>
        <p v-if="testHandoff" class="muted">{{ testHandoff }}
          <button type="button" class="link-btn" @click="copyTestHandoff">{{ copyStatus || t("work.stage.copy") }}</button>
        </p>
        <p v-if="result.truncated">{{ t("work.receipts.partial", { bytes: result.stored_bytes }) }}</p>
        <details :open="!result.ok">
          <summary>{{ t("connector.diagnostic") }}</summary>
          <p v-if="!result.ok">{{ result.message }}</p>
          <p v-if="result.expected_schema_keys">{{ t("connector.fieldsDeclared") }} · {{ result.expected_schema_keys.join(", ") || "—" }}</p>
          <p v-if="result.actual_sent_keys">{{ t("connector.fieldsSent") }} · {{ result.actual_sent_keys.join(", ") || "—" }}</p>
          <details v-if="result.mapping_input" class="diag-card">
            <summary>{{ t("work.stage.mapping") }}</summary>
            <pre style="white-space: pre-wrap; overflow-wrap: anywhere">{{ JSON.stringify(result.mapping_input, null, 2) }}</pre>
          </details>
          <RequestPreview :requests="result.request_preview" :logs="result.debug_logs" :trace="result.traceback" />
        </details>
        <template v-if="result.result !== undefined">
          <h3 class="receipt-heading">{{ t("connector.testReceiptTitle") }}</h3>
          <pre class="code-preview trial-original">{{ JSON.stringify(result.result, null, 2) }}</pre>
        </template>
      </div>
      <template #footer>
        <button v-if="result" type="button" class="link-btn" :class="{ error: !result.passed }" role="status"
          style="min-width:0; overflow-wrap:anywhere" @click="receipt?.scrollIntoView({behavior:'smooth', block:'start'})">{{ testSummary }} ↑</button>
        <p v-if="formError" class="error" role="alert">{{ formError }}</p>
        <button class="btn primary" type="button" :disabled="busy" @click="doTrial">
          {{ busy ? t("connector.testingBtn") : t("connector.runTestBtn") }}
        </button>
      </template>
    </DetailDrawer>

    <DetailDrawer v-if="drawer === 'import'" :title="t('connector.importTitle')" @close="close">
      <label class="btn file-choice">
        {{ t("connector.choosePack") }}
        <input type="file" accept=".json,.zip" @change="selectPack" />
      </label>
      <small v-if="file" class="file-picked">{{ file.name }}</small>
      <template v-if="preview">
        <h3>{{ preview.connector.name }}</h3>
        <div
          class="network-review"
          :class="{ relaxed: preview.connector.allow_insecure_http || preview.connector.skip_tls_verify }"
        >
          <strong>{{ t("connector.author.network") }}</strong>
          <dl class="import-review">
            <dt>{{ t("connector.envTest") }}</dt><dd>{{ preview.connector.base_url_test || t("connector.notConfigured") }}</dd>
            <dt>{{ t("connector.envProd") }}</dt><dd>{{ preview.connector.base_url_prod || t("connector.notConfigured") }}</dd>
            <dt>{{ t("connector.allowedHosts") }}</dt><dd>{{ preview.connector.allowed_hosts.join(", ") || t("connector.notConfigured") }}</dd>
            <dt>{{ t("connector.author.common") }}</dt><dd>{{ preview.connector.common_source ? t("connector.author.commonLines", { count: preview.connector.common_source.split("\n").length }) : t("admin.none") }}</dd>
          </dl>
          <div class="policy-pills">
            <span class="policy-pill" :class="{ warn: preview.connector.allow_insecure_http }">
              {{ preview.connector.allow_insecure_http ? t("connector.author.http") : t("connector.author.httpsStrict") }}
            </span>
            <span v-if="preview.connector.skip_tls_verify" class="policy-pill warn">
              {{ t("connector.author.tls") }}
            </span>
          </div>
          <p v-if="preview.connector.allow_insecure_http || preview.connector.skip_tls_verify" class="review-warn">
            {{ t("connector.author.networkWarning") }}
          </p>
        </div>
        <p v-if="preview.connector.description">{{ preview.connector.description }}</p>
        <p>
          {{ t("connector.requiredCreds") }}　{{ preview.connector.credential_fields.join(t("admin.listSep")) || t("admin.none") }}
        </p>
        <article v-for="cap in preview.capabilities" :key="cap.name" class="item">
          <strong>{{ cap.title }}</strong>
          <small>
            {{ drivers[cap.driver] || cap.driver }} ·
            {{ cap.kind === "capture" ? t("connector.kindCapture") : t("connector.kindAction") }}
          </small>
          <dl v-if="cap.targets?.length" class="import-review">
            <template v-for="target in cap.targets" :key="target.environment + target.phase">
              <dt>{{ target.environment === "test" ? t("connector.envTest") : t("connector.envProd") }} · {{ target.phase === "reconcile" ? t("connector.reconcileLabel") : cap.kind === "capture" ? t("connector.kindCapture") : t("connector.kindAction") }}</dt>
              <dd><code>{{ target.target }}</code></dd>
            </template>
          </dl>
          <small v-else-if="cap.driver === 'python_isolated'">{{ t("connector.scriptTarget") }}</small>
        </article>
      </template>
      <template #footer>
        <p v-if="formError" class="error">{{ formError }}</p>
        <button class="btn primary" type="button" :disabled="!preview || busy" @click="inspectPack(true)">
          {{ t("connector.confirmImport") }}
        </button>
      </template>
    </DetailDrawer>

    <DetailDrawer v-if="drawer === 'move'" :title="t('connector.moveTitle')" @close="close">
      <label class="field">
        {{ t("connector.moveFieldLabel") }}
        <select v-model="moveTarget">
          <option v-for="s in moveSystems" :key="s.id" :value="s.id">{{ s.name }}</option>
        </select>
      </label>
      <template #footer>
        <button class="btn primary" type="button" @click="startMove">{{ t("connector.reviewCapConfig") }}</button>
      </template>
    </DetailDrawer>
  </main>
</template>

<style scoped>
.connectors-page {
  max-width: 1250px;
}
.connectors-page.embedded {
  width: 100%;
  max-width: none;
  padding: 16px 20px 24px;
}
.embedded .directory {
  display: block;
}
.embedded .page-head {
  margin-bottom: 14px;
}
.embedded .page-head h1 {
  font-size: 16px;
}
.directory {
  display: grid;
  grid-template-columns: minmax(205px, 27%) minmax(0, 1fr);
  gap: 18px;
  align-items: start;
}
.directory > .card-block {
  margin: 0;
  min-width: 0;
}
.index .toolbar.index-actions { flex-wrap: nowrap; gap: 6px; margin-bottom: 10px; }
.index .index-new-btn { flex: 1 1 auto; min-width: 0; white-space: nowrap; }
.index .index-import-btn { flex: 0 0 auto; width: 32px; height: 32px; padding: 0; color: var(--muted); }
.index .index-import-btn:hover { color: var(--ink); }
.workspace {
  container-type: inline-size;
  container-name: conn-ws;
}
.sys-head {
  flex-wrap: nowrap;
  align-items: flex-start;
  gap: 12px;
}
.sys-head-info {
  min-width: 0;
  flex: 1 1 auto;
}
.sys-head-actions {
  flex-wrap: nowrap;
  flex-shrink: 0;
  gap: 6px;
}
.sys-edit-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
}
.sys-more-btn {
  width: 30px;
  height: 30px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--muted);
}
.sys-more-btn:hover {
  color: var(--ink);
}
.export-menu-sep {
  height: 1px;
  background: var(--line);
  margin: 8px 0;
}
.export-delete-btn {
  width: 100%;
  justify-content: flex-start;
}
@container conn-ws (max-width: 560px) {
  .sys-edit-btn {
    width: 30px;
    height: 30px;
    padding: 0;
    justify-content: center;
  }
  .sys-edit-btn .btn-label {
    display: none;
  }
}
.index {
  padding: 14px;
  max-height: min(68dvh, 720px);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.index-search {
  flex: 0 0 auto;
  margin: 0 0 8px;
}
.index-list {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}
.index-pager {
  flex: 0 0 auto;
  padding-top: 8px;
  border-top: 1px solid #f0ebe2;
}
.system {
  display: grid;
  gap: 5px;
  width: 100%;
  padding: 12px;
  border: 0;
  background: transparent;
  text-align: left;
  color: var(--ink);
  border-radius: 8px;
  cursor: pointer;
}
.system[aria-pressed="true"] {
  background: var(--wash, #f2ece1);
}
.system span,
.heading,
.item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.item,
.heading {
  flex-wrap: wrap;
}
.item {
  padding: 15px 4px;
  border-bottom: 1px solid var(--line);
  transition: background 180ms ease;
}
.item:last-child {
  border: 0;
}
.item.changed {
  background: #f4fbf6;
  border-left: 3px solid var(--good, #246d49);
  padding: 14px 12px;
  border-radius: 9px;
  margin: 6px 0;
  border-bottom: 0;
}
.item small {
  display: block;
  color: var(--muted);
  margin-top: 4px;
}
.item .verified {
  color: var(--green, #246d49);
}
.cap-protocol-details {
  margin-top: 4px;
  font-size: 11.5px;
  color: var(--muted);
}
.protocol-badge {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.02em;
  background: rgba(120, 113, 108, 0.14);
  color: var(--ink);
  flex-shrink: 0;
}
.protocol-badge.proto-mcp_sealed {
  background: rgba(34, 116, 165, 0.14);
  color: #17547a;
}
.protocol-badge.proto-http_declarative {
  background: rgba(182, 124, 52, 0.16);
  color: #8c5319;
}
.protocol-badge.proto-python_isolated {
  background: rgba(32, 116, 72, 0.14);
  color: #1a5c39;
}
.cap-target {
  font-size: 11px;
  color: var(--muted);
  background: var(--surface-soft, #f6f2ea);
  padding: 1px 6px;
  border-radius: 4px;
  max-width: 260px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cap-protocol-details > summary {
  cursor: pointer;
  color: var(--muted);
}
.cap-info {
  min-width: 0;
  flex: 1 1 200px;
}
.cap-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.linked-badge {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 5px;
  background: #e6f3eb;
  color: #246134;
}
.heading h2 {
  margin: 2px 0;
}
.cap-tabs-head {
  align-items: flex-end;
  border-bottom: 1px solid var(--line);
  margin-bottom: 4px;
  padding-bottom: 0;
}
.cap-tabs-head .tabs {
  border-bottom: 0;
  margin-bottom: -1px;
}
.cap-tabs-head .btn {
  margin-bottom: 6px;
}
.sys-desc {
  margin: 4px 0 0;
  font-size: 13px;
}
.env {
  margin: 12px 0 16px;
  padding: 10px 12px;
  background: var(--surface-soft, #faf7f2);
  border: 0;
  border-radius: 8px;
  font-size: 13px;
}
.env-body {
  margin-top: 10px;
  display: grid;
  gap: 6px;
}
.env-body p {
  margin: 0;
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.env-label {
  color: var(--muted);
}
.policy-pills {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 4px;
}
.conn-health {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex-shrink: 0;
}
.conn-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  flex-shrink: 0;
}
.policy-pill {
  font-size: 11.5px;
  padding: 2px 6px;
  border-radius: 4px;
  background: #efeae0;
  color: var(--ink-soft, #474139);
}
.policy-pill.warn {
  background: #fbf1df;
  color: #8a4b12;
  border: 1px solid #e6c68f;
  font-weight: 500;
}
.common-preview {
  margin-top: 6px;
  padding-top: 8px;
  border-top: 1px dashed #e2d8c8;
}
.code-preview {
  margin: 8px 0 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid #ece5d8;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 280px;
  overflow: auto;
}
.code-preview.trial-original { max-height: none; overflow-wrap: anywhere; }
.code-area {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px;
  line-height: 1.5;
}
.drawer-grid {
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
.disclosure-card {
  margin: 12px 0;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--paper, #faf7f2);
  border: 1px solid var(--line);
}
.disclosure-card summary {
  cursor: pointer;
  font-size: 13px;
  font-weight: 500;
}
.disclosure-body {
  margin-top: 10px;
}
.hint-text {
  font-size: 12px;
  font-weight: 400;
}
.import-review { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: .4rem 1rem; margin: .6rem 0; font-size: .88rem; }
.import-review dt { color: var(--muted); }
.import-review dd { margin: 0; overflow-wrap: anywhere; }
.network-review {
  margin: 12px 0;
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--paper, #faf7f2);
  border: 1px solid var(--line);
  display: grid;
  gap: 6px;
}
.network-review.relaxed {
  background: #fdf6e9;
  border-color: #e6c68f;
  border-left: 3px solid #c97a16;
}
.review-hosts {
  font-size: 12.5px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  overflow-wrap: anywhere;
}
.review-warn {
  margin: 4px 0 0;
  font-size: 12px;
  color: #8a4b12;
  line-height: 1.5;
}
.file-picked {
  display: inline-block;
  margin-left: 10px;
  color: var(--muted);
}
.receipt-heading {
  margin: 16px 0 8px;
  font-size: 13.5px;
}
.exports {
  position: relative;
}
.exports small {
  display: block;
  max-width: 16rem;
  margin-block: 8px;
  color: var(--muted);
}
.exports a {
  display: block;
  white-space: nowrap;
  padding: 5px 0;
}
.exports summary {
  list-style: none;
  cursor: pointer;
}
.exports summary::-webkit-details-marker {
  display: none;
}
.export-menu {
  position: absolute;
  right: 0;
  z-index: 4;
  width: min(220px, 75vw);
  padding: 12px;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 10px;
  box-shadow: 0 6px 24px #3028171a;
}
summary {
  cursor: pointer;
}
.empty {
  padding: 28px 16px;
  text-align: center;
  margin: 0;
}
fieldset {
  margin: 14px 0;
  border: 1px solid var(--line);
  border-radius: 10px;
}
.linked-sources {
  display: grid;
  gap: 10px;
  margin: 12px 0;
}
.linked-source-card {
  padding: 12px 14px;
  border: 1px solid #e2d5c1;
  border-radius: 10px;
  background: #fcfaf5;
}
.linked-source-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.linked-source-head > div:first-child {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.linked-source-notice {
  margin: 8px 0 0;
  font-size: 12.5px;
  color: #2f6c43;
}
.linked-source-tools {
  margin-top: 8px;
}
.linked-source-tools summary {
  font-size: 12.5px;
  color: #75481f;
  font-weight: 500;
}
.source-filter-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 8px 0;
}
.source-search {
  flex: 1 1 160px;
  min-width: 140px;
  padding: 5px 9px;
  font-size: 12.5px;
}
.inline-tool-list {
  display: grid;
  gap: 6px;
  max-height: 280px;
  overflow: auto;
  padding-right: 2px;
}
.inline-tool-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px;
  border: 1px solid #ece3d4;
  border-radius: 8px;
  background: #fff;
}
.inline-tool-check {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  min-width: 0;
  flex: 1;
  cursor: pointer;
}
.inline-tool-meta {
  display: grid;
  gap: 2px;
  min-width: 0;
}
.inline-tool-meta code {
  font-size: 12.5px;
  word-break: break-all;
}
.inline-tool-meta small {
  font-size: 11.5px;
  display: -webkit-box;
  -webkit-line-clamp: 1;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.inline-tool-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.pill-toggle {
  border: 1px solid #dfd2be;
  background: #f6efe4;
  color: #7c4d12;
  border-radius: 5px;
  padding: 2px 7px;
  font-size: 11.5px;
  cursor: pointer;
}
.pill-toggle.ro {
  border-color: #c8dfc9;
  background: #eef6ef;
  color: #2f6c43;
}
@media (max-width: 800px) {
  .directory {
    grid-template-columns: 1fr;
  }
  .index {
    max-height: 38dvh;
    overflow: auto;
  }
}
</style>
