<script setup lang="ts">
import { computed, ref } from "vue";
import { type McpServiceInfo, type McpSubscription, type McpTool } from "../api";
import { formatDateTime, t } from "../i18n";
import DetailDrawer from "./DetailDrawer.vue";
import MarkdownText from "./MarkdownText.vue";
import McpToolToggles from "./McpToolToggles.vue";

const props = defineProps<{ service: McpServiceInfo; subscription?: McpSubscription }>();
const emit = defineEmits<{ close: []; changed: [] }>();
const query = ref("");
const tab = ref("tools");
const tools = computed(() => (props.service.tools || []).filter((tool) =>
  `${tool.name} ${tool.title || ''} ${tool.description || ''}`.toLocaleLowerCase().includes(query.value.trim().toLocaleLowerCase()),
));
const healthLabel = computed(() => ({
  ok: t("mcp.detailHealthOk"),
  degraded: t("mcp.detailHealthDegraded"),
  down: t("mcp.detailHealthDown"),
  unknown: t("mcp.detailHealthUnknown"),
}[props.service.health?.status || "unknown"]));
function parameters(tool: McpTool) {
  const schema = tool.input_schema || {};
  const required = Array.isArray(schema.required) ? schema.required : [];
  const properties = schema.properties && typeof schema.properties === "object" ? schema.properties : {};
  return Object.entries(properties).map(([name, value]) => {
    const field = value && typeof value === "object" ? value as Record<string, unknown> : {};
    return { name, type: Array.isArray(field.type) ? field.type.join(" / ") : String(field.type || "—"), description: String(field.description || t("admin.noDescription")), required: required.includes(name) };
  });
}
</script>

<template>
  <DetailDrawer :title="service.title || service.name" :subtitle="service.name" :eyebrow="t('mcp.detailEyebrow')" @close="emit('close')">
    <div class="service-badges">
      <span class="pill">{{ service.transport.toUpperCase() }}</span>
      <span class="pill" :class="{ published: service.status === 'published' }">{{ service.status === "published" ? t("admin.published") : t("admin.disabled") }}</span>
      <span class="pill" :class="{ published: service.health?.status === 'ok', 'health-bad': ['down', 'degraded'].includes(service.health?.status || '') }">{{ healthLabel }}</span>
    </div>
    <p class="service-description">{{ service.description || t("mcp.noServiceDescPeriod") }}</p>
    <dl class="service-meta">
      <div><dt>{{ t("mcp.metaCatalog") }}</dt><dd>{{ t("mcp.toolCount", { count: service.tools?.length || 0 }) }}</dd></div>
      <div><dt>{{ t("mcp.metaLastChecked") }}</dt><dd>{{ service.health?.checked_at ? formatDateTime(service.health.checked_at) : t("mcp.detailHealthUnknown") }}</dd></div>
      <div><dt>{{ t("mcp.metaRequiredCreds") }}</dt><dd>{{ (service.auth_schema || []).map((field) => field.label || field.key).join(t("admin.listSep")) || t("mcp.noCredsNeeded") }}</dd></div>
    </dl>
    <p v-if="service.health?.error" class="error">{{ service.health.error }}</p>
    <nav v-if="subscription" class="tabs" :aria-label="t('mcp.detailTabsAria')">
      <button class="tab" :class="{ active: tab === 'tools' }" @click="tab = 'tools'">{{ t("mcp.tabToolDocs") }}</button>
      <button class="tab" :class="{ active: tab === 'access' }" @click="tab = 'access'">{{ t("mcp.tabToolAccess") }}</button>
    </nav>
    <McpToolToggles v-if="subscription && tab === 'access'" :sub="subscription" @changed="emit('changed')" />
    <section v-else class="service-tools">
      <div class="section-head"><h3 class="section-title">{{ t("mcp.tabToolDocs") }}</h3><span class="muted">{{ tools.length }} / {{ service.tools?.length || 0 }}</span></div>
      <input v-if="service.tools?.length" v-model="query" class="tool-search" type="search" :aria-label="t('mcp.searchToolsAria')" :placeholder="t('mcp.searchToolsPlaceholder')" />
      <p v-if="!service.tools?.length" class="empty-card">{{ t("mcp.emptyToolsHint") }}</p>
      <p v-else-if="!tools.length" class="empty-card">{{ t("mcp.noMatchingTools") }}</p>
      <details v-for="tool in tools" :key="tool.name" class="service-tool">
        <summary><span class="tool-heading"><strong>{{ tool.title || tool.name }}</strong><small v-if="tool.title">{{ tool.name }}</small></span><span class="pill" :class="{ published: tool.readonly }">{{ tool.readonly ? t("mcp.readonlyShort") : t("mcp.writeShort") }}</span><span class="tool-chevron" aria-hidden="true">›</span></summary>
        <div class="tool-detail">
          <p v-if="tool.seal_for_work" class="hint">{{ t("mcp.workOrderStepHint") }}</p>
          <MarkdownText :source="tool.description || t('mcp.noToolDesc')" />
          <h4>{{ t("mcp.inputParams") }}</h4>
          <div v-if="parameters(tool).length" class="parameter-list">
            <div v-for="field in parameters(tool)" :key="field.name" class="parameter-row">
              <div><code>{{ field.name }}</code><span class="muted">{{ field.type }}</span><span v-if="field.required" class="required-label">{{ t("connector.required") }}</span></div>
              <p>{{ field.description }}</p>
            </div>
          </div>
          <p v-else class="muted">{{ t("mcp.noDeclaredParams") }}</p>
          <details v-if="tool.input_schema" class="schema-source"><summary>{{ t("mcp.viewFullSchema") }}</summary><pre>{{ JSON.stringify(tool.input_schema, null, 2) }}</pre></details>
        </div>
      </details>
    </section>
  </DetailDrawer>
</template>

<style scoped>
.service-badges { display: flex; gap: 8px; flex-wrap: wrap; }
.service-description { color: var(--muted); line-height: 1.7; font-size: 14px; overflow-wrap: anywhere; }
.service-meta { margin: 20px 0 26px; padding: 16px; border-radius: 12px; background: var(--paper); font-size: 13px; }
.service-meta > div { display: flex; gap: 20px; margin: 8px 0; }
.service-meta dt { color: var(--muted); flex: 0 0 96px; }
.service-meta dd { margin: 0; overflow-wrap: anywhere; }
.health-bad { background: #fbeeee; color: var(--danger); }
.service-tools { margin-top: 24px; }
.tool-search { width: 100%; min-height: 38px; padding: 8px 12px; margin: 12px 0 16px; border: 1px solid var(--line); border-radius: 9px; background: var(--card); font-size: 13px; }
.service-tool { border: 1px solid var(--line); border-radius: 12px; margin-top: 10px; overflow: hidden; }
.service-tool > summary { display: flex; gap: 12px; padding: 16px; cursor: pointer; align-items: center; list-style: none; }
.service-tool > summary::-webkit-details-marker { display: none; }
.service-tool[open] > summary { background: var(--paper); border-bottom: 1px solid var(--line); }
.tool-heading { flex: 1; min-width: 0; overflow-wrap: anywhere; font-size: 14px; }
.tool-heading small { display: block; color: var(--muted); margin-top: 5px; }
.tool-chevron { color: var(--muted); font-size: 20px; }
.service-tool[open] .tool-chevron { transform: rotate(90deg); }
.tool-detail { padding: 0 16px 16px; font-size: 13px; overflow-wrap: anywhere; }
.tool-detail h4 { margin: 20px 0 10px; }
.parameter-row { padding: 12px 0; border-top: 1px solid var(--line); }
.parameter-row > div { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
.parameter-row p { margin: 7px 0 0; color: var(--muted); }
.required-label { color: var(--seal); font-size: 11px; }
.schema-source { margin-top: 12px; font-size: 12px; color: var(--muted); }
.schema-source summary { cursor: pointer; }
.schema-source pre { max-height: 320px; overflow: auto; background: var(--paper); padding: 12px; border-radius: 8px; }
</style>
