<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { api, type EnterpriseSkill, type McpHealth, type McpServiceInfo, type McpTool } from "../api";
import { formatDateTime, t } from "../i18n";
import SkillReview from "./skills/SkillReview.vue";
import NavIcon from "./NavIcon.vue";
const SkillEditor = defineAsyncComponent(() => import("./skills/SkillEditor.vue"));
const McpDetail = defineAsyncComponent(() => import("./McpDetail.vue"));

const props = defineProps<{ initialTab?: "skills" | "mcp" }>();
const tab = ref<"skills" | "mcp">(props.initialTab || "skills");
watch(
  () => props.initialTab,
  (value) => {
    if (value) tab.value = value;
  },
);

const skillDetail = ref("");
const detailIsEnterprise = ref(true);
const serviceDetail = ref("");
const selectedService = computed(() => services.value.find((item) => item.name === serviceDetail.value));
function viewSkill(name: string) { skillDetail.value = name; detailIsEnterprise.value = true; }
const skills = ref<EnterpriseSkill[]>([]);
const services = ref<McpServiceInfo[]>([]);
const pendingReviewCount = ref(0);
const skillsLoading = ref(false);
const mcpLoading = ref(false);
const skillsLoaded = ref(false);
const mcpLoaded = ref(false);
const skillsError = ref("");
const mcpError = ref("");
const skillsForbidden = ref(false);
const mcpForbidden = ref(false);
const actionError = ref("");
const error = computed({
  get: () => actionError.value || (tab.value === "skills" ? skillsError.value : mcpError.value),
  set: (v: string) => {
    actionError.value = v;
  },
});
const notice = ref("");
const skillForm = ref({ name: "", title: "", description: "", body: "", mandatory: false });
const showSkillModal = ref(false);
const showMcpModal = ref(false);

type DraftTool = McpTool & { include: boolean };
const emptyMcpForm = () => ({ name: "", title: "", description: "", transport: "stdio", command: "", args: "", url: "", auth: "" });
const mcpForm = ref(emptyMcpForm());
const testCreds = ref<Record<string, string>>({});
const discovered = ref<DraftTool[]>([]);
const discovery = ref<{ ok: boolean; error: string; elapsed_ms: number } | null>(null);
const discovering = ref(false);
const manualTool = ref("");
const checking = ref<Record<string, boolean>>({});
const editingService = ref<McpServiceInfo | null>(null);
const editTools = ref<McpTool[]>([]);

const authKeys = computed(() =>
  mcpForm.value.auth
    .split(/[,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean),
);

async function loadSkills() {
  skillsLoading.value = true;
  skillsError.value = "";
  skillsForbidden.value = false;
  try {
    skills.value = (await api.enterpriseSkills()).skills;
    skillsLoaded.value = true;
  } catch (item) {
    const status = (item as { status?: number })?.status;
    if (status === 403) {
      skillsForbidden.value = true;
      skillsError.value = t("admin.noModulePermission");
    } else {
      skillsError.value = item instanceof Error ? item.message : t("admin.loadFailed");
    }
  } finally {
    skillsLoading.value = false;
  }
}

async function loadMcp() {
  mcpLoading.value = true;
  mcpError.value = "";
  mcpForbidden.value = false;
  try {
    services.value = (await api.enterpriseMcp()).services;
    mcpLoaded.value = true;
  } catch (item) {
    const status = (item as { status?: number })?.status;
    if (status === 403) {
      mcpForbidden.value = true;
      mcpError.value = t("admin.noModulePermission");
    } else {
      mcpError.value = item instanceof Error ? item.message : t("admin.loadFailed");
    }
  } finally {
    mcpLoading.value = false;
  }
}

async function loadActiveTab(force = false) {
  actionError.value = "";
  if (tab.value === "skills") {
    if (force || !skillsLoaded.value) await loadSkills();
  } else {
    if (force || !mcpLoaded.value) await loadMcp();
  }
}

watch(tab, () => {
  void loadActiveTab(false);
});

function onPoolWindowKeydown(event: KeyboardEvent) {
  if (event.key !== "Escape") return;
  if (editingService.value) {
    editingService.value = null;
  } else if (showSkillModal.value) {
    showSkillModal.value = false;
  } else if (showMcpModal.value) {
    showMcpModal.value = false;
  }
}
onMounted(() => window.addEventListener("keydown", onPoolWindowKeydown));
onBeforeUnmount(() => window.removeEventListener("keydown", onPoolWindowKeydown));

async function publish() {
  error.value = "";
  try {
    await api.publishSkill(skillForm.value);
    skillForm.value = { name: "", title: "", description: "", body: "", mandatory: false };
    showSkillModal.value = false;
    await loadSkills();
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("skill.publishFailed");
  }
}

async function toggleSkill(item: EnterpriseSkill) {
  await api.setEnterpriseSkill(item.name, item.status !== "published");
  await loadSkills();
}

async function toggleMandatory(item: EnterpriseSkill) {
  await api.setEnterpriseSkillMandatory(item.name, !item.mandatory);
  await loadSkills();
}

function servicePayload(): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    name: mcpForm.value.name,
    title: mcpForm.value.title,
    description: mcpForm.value.description,
    transport: mcpForm.value.transport,
    auth_schema: authKeys.value.map((key) => ({ key, label: key })),
  };
  if (mcpForm.value.transport === "stdio") {
    payload.command = mcpForm.value.command;
    payload.args = mcpForm.value.args.split(/\s+/).filter(Boolean);
  } else {
    payload.url = mcpForm.value.url;
  }
  return payload;
}

async function discover() {
  error.value = "";
  notice.value = "";
  discovering.value = true;
  try {
    const credentials: Record<string, string> = {};
    for (const key of authKeys.value) if (testCreds.value[key]) credentials[key] = testCreds.value[key];
    const result = await api.discoverMcp({ ...servicePayload(), credentials });
    discovery.value = { ok: result.ok, error: result.error, elapsed_ms: result.elapsed_ms };
    if (result.ok) {
      const kept = new Map(discovered.value.map((item) => [item.name, item]));
      discovered.value = result.tools.map((tool) => {
        const old = kept.get(tool.name);
        return old && old.readonly_source === "admin"
          ? { ...tool, readonly: old.readonly, readonly_source: "admin", include: old.include }
          : { ...tool, include: old ? old.include : true };
      });
    }
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("mcp.testConnectFailed");
  } finally {
    discovering.value = false;
  }
}

function addManualTool() {
  const name = manualTool.value.trim();
  if (!name || discovered.value.some((item) => item.name === name)) return;
  discovered.value.push({ name, description: "", readonly: false, readonly_source: "admin", include: true });
  manualTool.value = "";
}

function markReadonly(tool: McpTool, value: boolean) {
  tool.readonly = value;
  tool.readonly_source = "admin";
  tool.destructive = value ? false : tool.destructive;
}

async function register() {
  error.value = "";
  const tools = discovered.value
    .filter((item) => item.include)
    .map(({ include: _include, ...tool }) => tool);
  try {
    await api.registerMcp({ ...servicePayload(), tools });
    notice.value = t("mcp.registeredNotice", { name: mcpForm.value.title || mcpForm.value.name, count: tools.length });
    mcpForm.value = emptyMcpForm();
    testCreds.value = {};
    discovered.value = [];
    discovery.value = null;
    showMcpModal.value = false;
    await loadMcp();
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("mcp.registerFailed");
  }
}

async function toggleMcp(item: McpServiceInfo) {
  await api.setEnterpriseMcp(item.name, item.status !== "published");
  await loadMcp();
}

async function check(item: McpServiceInfo, sync = false) {
  error.value = "";
  notice.value = "";
  checking.value = { ...checking.value, [item.name]: true };
  try {
    const result = await api.checkMcp(item.name, { sync });
    const extra = [] as string[];
    if (result.added.length) extra.push(t("mcp.serverAdded", { tools: result.added.join(t("admin.listSep")) }));
    if (result.missing.length) extra.push(t("mcp.serverMissing", { tools: result.missing.join(t("admin.listSep")) }));
    await loadMcp();
    if (result.ok) notice.value = t("mcp.checkOkNotice", {
      name: item.title || item.name,
      ms: result.elapsed_ms,
      synced: sync ? t("mcp.checkSyncedSuffix") : "",
      extra: extra.length ? t("mcp.checkExtraPrefix") + extra.join(t("mcp.checkExtraSep")) : "",
    });
    else error.value = t("mcp.checkFailNotice", { name: item.title || item.name, error: result.error });
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("mcp.checkFailed");
  } finally {
    checking.value = { ...checking.value, [item.name]: false };
  }
}

function startEdit(item: McpServiceInfo) {
  editingService.value = item;
  editTools.value = (item.tools || []).map((tool) => ({ ...tool }));
}

async function saveTools() {
  if (!editingService.value) return;
  const item = editingService.value;
  try {
    await api.setMcpTools(item.name, editTools.value);
    editingService.value = null;
    notice.value = t("mcp.savedFlagsNotice", { name: item.title || item.name });
    await loadMcp();
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("admin.saveFailed");
  }
}

function toolSummary(item: McpServiceInfo) {
  const tools = item.tools || [];
  if (!tools.length) return t("mcp.notSyncedYet");
  const ro = tools.filter((tool) => tool.readonly).length;
  return t("mcp.toolSummary", { total: tools.length, ro, rw: tools.length - ro });
}

const healthLabel = computed<Record<string, string>>(() => ({
  ok: t("mcp.healthOk"),
  degraded: t("mcp.healthDegraded"),
  down: t("mcp.healthDown"),
  unknown: t("mcp.healthUnknown"),
}));
const sourceLabel = computed<Record<string, string>>(() => ({
  check: t("mcp.sourceCheck"),
  discover: t("mcp.sourceDiscover"),
  session: t("mcp.sourceSession"),
}));

function healthOf(item: McpServiceInfo): McpHealth {
  return item.health || { status: "unknown", error: "", checked_at: null, last_ok_at: null, tool_count: 0, source: null };
}

function when(value: string | null | undefined) {
  return formatDateTime(value, { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function sourceText(tool: McpTool) {
  if (tool.readonly_source === "annotation") return t("mcp.flagSourceAnnotation");
  if (tool.readonly_source === "admin") return t("mcp.flagSourceAdmin");
  return t("mcp.flagSourceDefault");
}

onMounted(() => { void loadActiveTab(true); });
</script>

<template>
  <section class="page">
    <div class="page-head">
      <div>
        <h1 class="title">{{ tab === "mcp" ? t("mcp.poolTitle") : t("skill.poolTitle") }}</h1>
      </div>
      <div class="toolbar">
        <button v-if="tab === 'skills'" class="btn primary" type="button" @click="error = ''; showSkillModal = true">{{ t("skill.publishBtn") }}</button>
        <button v-else class="btn primary" type="button" @click="error = ''; showMcpModal = true">{{ t("mcp.registerBtn") }}</button>
      </div>
    </div>
    <p v-if="error && !showSkillModal && !showMcpModal" class="error">{{ error }}</p>
    <p v-if="notice" class="notice-bar">{{ notice }}</p>

    <!-- Enterprise Skills Card Grid -->
    <template v-if="tab === 'skills'">
      <section class="review-top-wrap">
        <div v-if="pendingReviewCount > 0" class="pending-review-banner">
          <span>{{ t("skill.pendingReviewBanner", { count: pendingReviewCount }) }}</span>
        </div>
        <SkillReview @changed="loadSkills" @pending-count="(n) => (pendingReviewCount = n)" />
      </section>

      <div v-if="skillsLoading && !skillsLoaded" class="card-block empty-card">
        <p class="hint">{{ t("admin.loading") }}</p>
      </div>
      <div v-else-if="skillsForbidden" class="card-block empty-card">
        <strong>{{ t("admin.noModulePermissionTitle") }}</strong>
        <p class="hint">{{ t("admin.noModulePermission") }}</p>
      </div>
      <div v-else-if="skillsError && !skills.length" class="card-block empty-card">
        <strong>{{ t("admin.loadFailed") }}</strong>
        <p class="hint">{{ skillsError }}</p>
      </div>
      <div v-else-if="!skills.length" class="card-block empty-card">
        <strong>{{ t("skill.emptyEnterpriseTitle") }}</strong>
        <p class="hint">{{ t("skill.emptyEnterpriseHint") }}</p>
      </div>
      <div v-else class="list-surface pool-list">
        <article
          v-for="item in skills"
          :key="item.name"
          class="list-surface-row pool-row"
          :class="{ 'is-disabled': item.status !== 'published' }"
        >
          <header class="pool-row-head">
            <div class="pool-row-ident">
              <h2 class="pool-row-title"><button class="resource-title" type="button" :title="item.name" @click="viewSkill(item.name)">{{ item.title || item.name }}</button></h2>
              <div class="entity-meta">
                <span>{{ item.current_version ? `v${item.current_version}` : t("skill.unpublished") }}</span>
                <template v-if="item.usage_count">
                  <span class="dot-sep">·</span>
                  <span v-if="item.completed_orders">{{ t("skill.completedCount", { count: item.completed_orders }) }}</span>
                  <span v-else>{{ item.unique_actors ? t("skill.usageWithActors", { count: item.usage_count, actors: item.unique_actors }) : t("skill.usageCount", { count: item.usage_count }) }}</span>
                </template>
              </div>
            </div>
            <div class="chip-stack-inline">
              <span v-if="item.mandatory" class="tag mandatory-tag">{{ t("skill.mandatoryTag") }}</span>
              <span class="status-chip" :class="item.status === 'published' ? 'st-done' : 'st-disabled'">
                <i class="status-dot" />{{ item.status === "published" ? t("admin.published") : t("admin.disabled") }}
              </span>
            </div>
          </header>

          <p class="card-desc">{{ item.description || t("admin.noDescription") }}</p>

          <footer class="pool-row-foot">
            <div class="toolbar wrap">
              <button class="btn ghost compact" type="button" @click="viewSkill(item.name)">{{ t("admin.viewDetailArrow") }}</button>
              <button class="btn soft compact" type="button" @click="toggleMandatory(item)">
                {{ item.mandatory ? t("skill.unsetMandatory") : t("skill.setMandatory") }}
              </button>
              <button class="btn ghost compact" type="button" @click="toggleSkill(item)">
                {{ item.status === "published" ? t("admin.disable") : t("admin.enable") }}
              </button>
            </div>
          </footer>
        </article>
      </div>

      <div v-if="showSkillModal" class="modal-mask" role="dialog" aria-modal="true" :aria-label="t('skill.publishModalAria')" @click.self="showSkillModal = false" @keydown.escape="showSkillModal = false">
        <div class="modal-panel">
          <header class="modal-head">
            <h3 class="modal-title">{{ t("skill.publishModalTitle") }}</h3>
            <button class="btn ghost icon-btn" type="button" :aria-label="t('admin.close')" @click="showSkillModal = false"><NavIcon name="close" :size="15" /></button>
          </header>
          <div class="modal-body">
            <p v-if="error" class="error">{{ error }}</p>
            <div class="form-grid-2">
              <label class="field">{{ t("skill.fieldName") }} <input v-model="skillForm.name" :placeholder="t('skill.fieldNamePlaceholder')" /></label>
              <label class="field">{{ t("skill.fieldTitle") }} <input v-model="skillForm.title" :placeholder="t('skill.fieldTitlePlaceholder')" /></label>
            </div>
            <label class="field">{{ t("skill.fieldDesc") }} <input v-model="skillForm.description" :placeholder="t('skill.fieldDescPlaceholder')" /></label>
            <label class="field">{{ t("skill.fieldBody") }} <textarea v-model="skillForm.body" rows="9" :placeholder="t('skill.fieldBodyPlaceholder')" /></label>
            <label class="check-row">
              <input v-model="skillForm.mandatory" type="checkbox" />
              <span>{{ t("skill.mandatoryCheckbox") }}</span>
            </label>
          </div>
          <footer class="modal-foot">
              <button class="btn ghost" type="button" @click="showSkillModal = false">{{ t("admin.cancel") }}</button>
              <button class="btn primary" type="button" :disabled="!skillForm.name.trim() || !skillForm.body.trim()" @click="publish">{{ t("skill.publishImmutableBtn") }}</button>
          </footer>
        </div>
      </div>
    </template>

    <!-- Enterprise MCP Card Grid -->
    <template v-else>
      <div v-if="mcpLoading && !mcpLoaded" class="card-block empty-card">
        <p class="hint">{{ t("admin.loading") }}</p>
      </div>
      <div v-else-if="mcpForbidden" class="card-block empty-card">
        <strong>{{ t("admin.noModulePermissionTitle") }}</strong>
        <p class="hint">{{ t("admin.noModulePermission") }}</p>
      </div>
      <div v-else-if="mcpError && !services.length" class="card-block empty-card">
        <strong>{{ t("admin.loadFailed") }}</strong>
        <p class="hint">{{ mcpError }}</p>
      </div>
      <div v-else-if="!services.length" class="card-block empty-card">
        <strong>{{ t("mcp.emptyEnterpriseTitle") }}</strong>
        <p class="hint">{{ t("mcp.emptyEnterpriseHint") }}</p>
      </div>
      <div v-else class="list-surface pool-list">
        <article
          v-for="item in services"
          :key="item.name"
          class="list-surface-row pool-row"
          :class="{ 'is-disabled': item.status !== 'published' }"
        >
          <header class="pool-row-head">
            <div class="pool-row-ident">
              <h2 class="pool-row-title"><button class="resource-title" type="button" @click="serviceDetail = item.name">{{ item.title || item.name }}</button></h2>
              <div class="entity-meta">
                <span class="tag">{{ item.transport === "http" ? "HTTP" : item.transport }}</span>
                <span>{{ toolSummary(item) }}</span>
              </div>
            </div>
            <div class="chip-stack-inline">
              <span class="pill" :class="'health-' + healthOf(item).status">
                {{ healthLabel[healthOf(item).status] || healthOf(item).status }}
              </span>
              <span class="status-chip" :class="item.status === 'published' ? 'st-done' : 'st-disabled'">
                <i class="status-dot" />{{ item.status === "published" ? t("admin.published") : t("admin.disabled") }}
              </span>
            </div>
          </header>

          <p class="card-desc">{{ item.description || t("mcp.noServiceDesc") }}</p>

          <div v-if="healthOf(item).checked_at || healthOf(item).error" class="mcp-health-line">
            <span v-if="healthOf(item).checked_at" class="muted">
              {{ t("mcp.lastChecked", { time: when(healthOf(item).checked_at), source: sourceLabel[healthOf(item).source || ""] || t("mcp.sourceDefault") }) }}
            </span>
            <span v-if="healthOf(item).error" class="health-error">{{ healthOf(item).error }}</span>
          </div>

          <footer class="pool-row-foot">
            <div class="toolbar wrap">
              <button class="btn ghost compact" type="button" @click="serviceDetail = item.name">{{ t("admin.viewDetail") }}</button>
              <button class="btn soft compact" type="button" :disabled="checking[item.name]" @click="check(item)">
                {{ checking[item.name] ? t("mcp.checking") : t("mcp.checkConnection") }}
              </button>
              <button class="btn ghost compact" type="button" :disabled="checking[item.name]" @click="check(item, true)">{{ t("mcp.syncCatalog") }}</button>
              <button class="btn ghost compact" type="button" @click="startEdit(item)">{{ t("mcp.rwFlags") }}</button>
              <button class="btn ghost compact" type="button" @click="toggleMcp(item)">
                {{ item.status === "published" ? t("admin.disable") : t("admin.enable") }}
              </button>
            </div>
          </footer>
        </article>
      </div>

      <!-- Edit Readonly Tool Flags Modal -->
      <div
        v-if="editingService"
        class="modal-mask"
        role="dialog"
        aria-modal="true"
        :aria-label="t('mcp.rwModalAria')"
        @click.self="editingService = null"
        @keydown.escape="editingService = null"
      >
        <div class="modal-panel modal-wide">
          <header class="modal-head">
            <h3 class="modal-title">{{ t("mcp.rwModalTitle", { name: editingService.title || editingService.name }) }}</h3>
            <button class="btn ghost icon-btn" type="button" :aria-label="t('admin.close')" @click="editingService = null"><NavIcon name="close" :size="15" /></button>
          </header>
          <div class="modal-body">
            <p v-if="!editTools.length" class="muted">{{ t("mcp.emptyToolsSyncHint") }}</p>
            <div v-else class="tool-card-list">
              <div v-for="tool in editTools" :key="tool.name" class="tool-flag-card">
                <div class="tool-flag-main">
                  <code>{{ tool.name }}</code>
                  <span class="tag">{{ sourceText(tool) }}</span>
                  <div class="muted" style="font-size: 12.5px; margin-top: 3px">{{ tool.description || t("admin.noDescription") }}</div>
                </div>
                <label class="check-row" style="flex-shrink: 0">
                  <input
                    type="checkbox"
                    :checked="tool.readonly"
                    @change="markReadonly(tool, ($event.target as HTMLInputElement).checked)"
                  />
                  <span>{{ tool.readonly ? t("mcp.readonlyAuto") : t("mcp.writeConfirm") }}</span>
                </label>
              </div>
            </div>
          </div>
          <footer class="modal-foot">
              <button class="btn ghost" type="button" @click="editingService = null">{{ t("admin.cancel") }}</button>
              <button v-if="editTools.length" class="btn primary" type="button" @click="saveTools">{{ t("mcp.saveFlagsBtn") }}</button>
          </footer>
        </div>
      </div>

      <!-- Register MCP Modal -->
      <div v-if="showMcpModal" class="modal-mask" role="dialog" aria-modal="true" :aria-label="t('mcp.registerModalAria')" @click.self="showMcpModal = false" @keydown.escape="showMcpModal = false">
        <div class="modal-panel modal-wide">
          <header class="modal-head">
            <h3 class="modal-title">{{ t("mcp.registerModalTitle") }}</h3>
            <button class="btn ghost icon-btn" type="button" :aria-label="t('admin.close')" @click="showMcpModal = false"><NavIcon name="close" :size="15" /></button>
          </header>
          <div class="modal-body">
            <p v-if="error" class="error">{{ error }}</p>
            <div class="form-grid-2">
              <label class="field">{{ t("skill.fieldName") }} <input v-model="mcpForm.name" :placeholder="t('mcp.fieldNamePlaceholder')" /></label>
              <label class="field">{{ t("skill.fieldTitle") }} <input v-model="mcpForm.title" :placeholder="t('mcp.fieldTitlePlaceholder')" /></label>
            </div>
            <label class="field">{{ t("mcp.fieldDesc") }} <input v-model="mcpForm.description" :placeholder="t('mcp.fieldDescPlaceholder')" /></label>
            <div class="form-grid-2">
              <label class="field">
                {{ t("mcp.fieldTransport") }}
                <select v-model="mcpForm.transport">
                  <option value="stdio">stdio</option>
                  <option value="http">streamable HTTP</option>
                </select>
              </label>
              <label class="field">{{ t("mcp.fieldAuth") }} <input v-model="mcpForm.auth" placeholder="token" /></label>
            </div>
            <div v-if="mcpForm.transport === 'stdio'" class="form-grid-2">
              <label class="field">{{ t("mcp.fieldCommand") }} <input v-model="mcpForm.command" placeholder="python" /></label>
              <label class="field">{{ t("mcp.fieldArgs") }} <input v-model="mcpForm.args" placeholder="-m my_server" /></label>
            </div>
            <label v-else class="field">{{ t("mcp.fieldUrl") }} <input v-model="mcpForm.url" placeholder="https://" /></label>
            <div v-for="key in authKeys" :key="key" class="field">
              {{ t("mcp.testCredField", { key }) }}
              <input v-model="testCreds[key]" type="password" autocomplete="off" />
            </div>
            <div class="toolbar wrap" style="margin: 12px 0">
              <button class="btn soft" type="button" :disabled="discovering || !mcpForm.name" @click="discover">
                {{ discovering ? t("mcp.discovering") : t("mcp.discoverBtn") }}
              </button>
            </div>
            <p v-if="discovery && discovery.ok" class="mcp-ok">{{ t("mcp.discoverOk", { ms: discovery.elapsed_ms, count: discovered.length }) }}</p>
            <p v-if="discovery && !discovery.ok" class="error">{{ t("mcp.discoverFail", { error: discovery.error }) }}</p>

            <div v-if="discovered.length" class="tool-card-list">
              <div v-for="tool in discovered" :key="tool.name" class="tool-flag-card">
                <label class="check-row" style="flex: 1; min-width: 0">
                  <input v-model="tool.include" type="checkbox" />
                  <div style="min-width: 0">
                    <code>{{ tool.name }}</code>
                    <div class="muted" style="font-size: 12px">{{ tool.description || t("admin.noDescription") }}</div>
                  </div>
                </label>
                <label class="check-row" style="flex-shrink: 0">
                  <input
                    type="checkbox"
                    :checked="tool.readonly"
                    @change="markReadonly(tool, ($event.target as HTMLInputElement).checked)"
                  />
                  <span>{{ tool.readonly ? t("mcp.readonlyShort") : t("mcp.writeShort") }}</span>
                </label>
              </div>
            </div>
            <details class="manual">
              <summary class="muted">{{ t("mcp.manualSummary") }}</summary>
              <div class="toolbar" style="margin-top: 6px">
                <input v-model="manualTool" placeholder="tool_name" @keyup.enter="addManualTool" />
                <button class="btn compact" type="button" @click="addManualTool">{{ t("admin.add") }}</button>
              </div>
            </details>
            <p class="hint">{{ t("mcp.registerHint") }}</p>
          </div>
          <footer class="modal-foot">
              <button class="btn ghost" type="button" @click="showMcpModal = false">{{ t("admin.cancel") }}</button>
              <button class="btn primary" type="button" :disabled="!mcpForm.name" @click="register">
                {{ discovered.length ? t("mcp.registerSubmitCount", { count: discovered.filter((tool) => tool.include).length }) : t("mcp.registerSubmit") }}
              </button>
          </footer>
        </div>
      </div>
    </template>
    <SkillEditor v-if="skillDetail" :name="skillDetail" :enterprise="detailIsEnterprise" @close="skillDetail = ''" @changed="loadSkills" @renamed="(name) => { skillDetail = name; detailIsEnterprise = false; }" />
    <McpDetail v-if="selectedService" :service="selectedService" @close="serviceDetail = ''" />
  </section>
</template>

<style scoped>
.pool-row {
  gap: 8px;
}
.pool-row-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px 16px;
  flex-wrap: wrap;
}
.pool-row-ident {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  flex: 1 1 240px;
}
.pool-row-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  line-height: 1.35;
}
.pool-row-ident .entity-meta {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 0;
}
.pool-row-ident code {
  font-size: 12px;
  color: var(--muted);
}
.chip-stack-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.pool-row-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px 12px;
  flex-wrap: wrap;
  margin-top: 2px;
}
.mandatory-tag {
  background: var(--brand-soft, #f4e6d3);
  color: var(--brand, #8a4b12);
}
.card-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.55;
  color: var(--muted);
}
.mcp-health-line {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 12px;
  font-size: 12px;
}
.health-error {
  color: var(--danger);
  word-break: break-word;
}
.pill.health-ok { background: #e5f2ea; color: var(--good); }
.pill.health-degraded { background: #fbf1dc; color: #9a6400; }
.pill.health-down { background: #fbeeee; color: var(--danger); }
.pill.health-unknown { background: #eee; color: var(--muted); }
.tool-card-list {
  display: grid;
  gap: 8px;
  margin: 10px 0;
}
.tool-flag-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--surface-soft, #faf7f2);
  border: 1px solid var(--line);
}
.tool-flag-main {
  flex: 1 1 200px;
  min-width: 0;
}
.mcp-ok { color: var(--good); font-size: 13px; }
.manual { margin: 8px 0; }
</style>
