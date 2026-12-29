<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { api, formatShortTime, formatTime, type ChatSessionSummary } from "../api";
import { localeTag, t } from "../i18n";

const rows = ref<ChatSessionSummary[]>([]);
const error = ref("");
const loading = ref(true);

async function load() {
  loading.value = true;
  error.value = "";
  try {
    rows.value = (await api.listSessions()).sessions;
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("settings.usage.errLoad");
  } finally {
    loading.value = false;
  }
}

const used = computed(() =>
  rows.value.filter((row) => row.usage && (row.usage.input_tokens || 0) + (row.usage.output_tokens || 0) > 0),
);
const totals = computed(() => {
  const sum = { input: 0, output: 0, cache: 0, turns: 0 };
  for (const row of used.value) {
    sum.input += row.usage?.input_tokens || 0;
    sum.output += row.usage?.output_tokens || 0;
    sum.cache += row.usage?.cache_tokens || 0;
    sum.turns += row.usage?.turns || 0;
  }
  return sum;
});
const top = computed(() =>
  [...used.value]
    .sort(
      (a, b) =>
        (b.usage?.input_tokens || 0) +
        (b.usage?.output_tokens || 0) -
        ((a.usage?.input_tokens || 0) + (a.usage?.output_tokens || 0)),
    )
    .slice(0, 20),
);

function n(value?: number) {
  return (value || 0).toLocaleString(localeTag());
}

onMounted(load);
</script>

<template>
  <section class="settings-tab usage-panel">
    <p v-if="error" class="error">{{ error }}</p>

    <div class="list-surface usage-metric-strip">
      <div class="usage-stat">
        <span class="muted">{{ t("settings.usage.totalInput") }}</span>
        <strong>{{ n(totals.input) }}</strong>
      </div>
      <div class="usage-stat">
        <span class="muted">{{ t("settings.usage.totalOutput") }}</span>
        <strong>{{ n(totals.output) }}</strong>
      </div>
      <div class="usage-stat">
        <span class="muted">{{ t("settings.usage.cacheTokens") }}</span>
        <strong>{{ n(totals.cache) }}</strong>
      </div>
      <div class="usage-stat">
        <span class="muted">{{ t("settings.usage.activeChats") }}</span>
        <strong>{{ used.length }}</strong>
      </div>
    </div>

    <div v-if="loading" class="card-block empty-card">{{ t("settings.usage.loading") }}</div>
    <div v-else-if="!top.length" class="card-block empty-card">{{ t("settings.usage.empty") }}</div>
    <div v-else class="list-surface usage-session-list">
      <RouterLink v-for="row in top" :key="row.id" class="list-surface-row usage-session-row" :to="`/chat/${row.id}`">
        <div class="usage-row-main">
          <strong class="usage-row-title">{{ row.title || t("settings.usage.untitledChat") }}</strong>
          <span class="tag">{{ t("settings.usage.contextPct", { pct: Math.round(((row.usage?.ratio as number) || 0) * 100) }) }}</span>
        </div>
        <div class="usage-row-nums">
          <span>{{ t("settings.usage.input") }} <strong>{{ n(row.usage?.input_tokens) }}</strong></span>
          <span>{{ t("settings.usage.output") }} <strong>{{ n(row.usage?.output_tokens) }}</strong></span>
          <span class="muted usage-row-time" :title="formatTime(row.updated_at)">{{ formatShortTime(row.updated_at) }}</span>
        </div>
      </RouterLink>
    </div>
  </section>
</template>

<style scoped>
.usage-metric-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  margin-bottom: 16px;
}
.usage-stat {
  overflow-wrap: anywhere;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 14px 18px;
  border-right: 1px solid #f0ebe2;
}
.usage-stat:last-child {
  border-right: 0;
}
@media (max-width: 1170px) {
  .usage-metric-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .usage-stat:nth-child(2n) { border-right: 0; }
  .usage-stat:nth-child(-n + 2) { border-bottom: 1px solid #f0ebe2; }
}
.usage-stat span {
  font-size: 12px;
  font-weight: 500;
}
.usage-stat strong {
  font-size: 22px;
  font-weight: 600;
  line-height: 1.2;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: var(--ink);
}
.usage-session-row {
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  padding: 12px 18px;
  gap: 8px 16px;
  flex-wrap: wrap;
  text-decoration: none;
  color: inherit;
  transition: background-color 140ms ease;
}
.usage-session-row:hover {
  background: var(--surface-soft, #faf7f2);
}
.usage-row-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1 1 220px;
}
.usage-row-title {
  font-size: 14px;
  font-weight: 500;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.usage-row-nums {
  display: flex;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
  font-size: 12.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.usage-row-nums strong {
  color: var(--ink);
  font-weight: 600;
}
.usage-row-time {
  min-width: 112px;
  text-align: right;
}
@media (max-width: 640px) {
  .usage-row-time {
    min-width: 0;
    text-align: left;
  }
}
</style>
