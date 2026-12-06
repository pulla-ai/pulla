<script setup lang="ts">
// Per-tool on/off for one MCP subscription. Only enabled tools are exposed at runtime.
import { computed, ref } from "vue";
import { api, type McpSubscription } from "../api";
import { t } from "../i18n";

const props = defineProps<{ sub: McpSubscription }>();
const emit = defineEmits<{ (e: "changed"): void }>();
const saving = ref(false);
const error = ref("");

const catalog = computed(() => props.sub.catalog?.tools || []);
const enabledSet = computed(() => new Set(props.sub.tools ?? catalog.value.map((tool) => tool.name)));
const enabledCount = computed(() => catalog.value.filter((tool) => enabledSet.value.has(tool.name)).length);
const health = computed(() => props.sub.catalog?.health);
const healthText = computed<Record<string, string>>(() => ({
  ok: t("mcp.detailHealthOk"),
  degraded: t("mcp.toggleHealthDegraded"),
  down: t("mcp.toggleHealthDown"),
}));

async function toggle(name: string, on: boolean) {
  const next = catalog.value.map((tool) => tool.name).filter((n) => (n === name ? on : enabledSet.value.has(n)));
  saving.value = true;
  error.value = "";
  try {
    await api.updateMcp(props.sub.service, { tools: next.length === catalog.value.length ? null : next });
    emit("changed");
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("admin.saveFailed");
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <div class="mcp-toggles">
    <div v-if="catalog.length" class="mcp-access-summary">
      <strong>{{ t("mcp.enabledSummary", { enabled: enabledCount, total: catalog.length }) }}</strong>
      <p class="muted">{{ t("mcp.enabledHint") }}</p>
    </div>
    <span v-else class="muted">{{ t("mcp.emptyEnterpriseCatalog") }}</span>
    <span v-if="health && health.status !== 'unknown' && health.status !== 'ok'" class="mcp-health" :title="health.error">
      {{ healthText[health.status] || health.status }}{{ health.error ? `：${health.error}` : "" }}
    </span>
    <ul v-if="catalog.length" class="mcp-tool-list">
      <li v-for="tool in catalog" :key="tool.name">
        <label>
          <input
            type="checkbox"
            :disabled="saving"
            :checked="enabledSet.has(tool.name)"
            @change="toggle(tool.name, ($event.target as HTMLInputElement).checked)"
          />
          <span class="mcp-tool-copy">
            <span class="mcp-tool-title"><code>{{ tool.name }}</code>
              <span class="mcp-badge" :class="tool.readonly ? 'ro' : 'rw'">{{ tool.readonly ? t("mcp.badgeReadonly") : t("mcp.badgeWrite") }}</span>
            </span>
            <span v-if="tool.description" class="muted">{{ tool.description }}</span>
          </span>
        </label>
      </li>
    </ul>
    <p v-if="error" class="error">{{ error }}</p>
  </div>
</template>

<style scoped>
.mcp-toggles { margin-top: 6px; }
.mcp-access-summary p { margin: 6px 0 16px; font-size: 13px; }
.mcp-tool-list { list-style: none; padding: 0; margin: 12px 0 0; display: grid; gap: 10px; }
.mcp-tool-list label { display: flex; gap: 12px; align-items: flex-start; font-size: 13px; padding: 16px; border: 1px solid var(--line); border-radius: 12px; cursor: pointer; }
.mcp-tool-list input { margin-top: 3px; flex-shrink: 0; }
.mcp-tool-copy { display: grid; gap: 8px; min-width: 0; overflow-wrap: anywhere; }
.mcp-tool-title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.mcp-badge { font-size: 11px; border-radius: 999px; padding: 1px 6px; white-space: nowrap; }
.mcp-badge.ro { background: #e5f2ea; color: var(--good); }
.mcp-badge.rw { background: #fbf1dc; color: #9a6400; }
.mcp-health { margin-left: 8px; font-size: 12px; color: var(--danger); }
</style>
