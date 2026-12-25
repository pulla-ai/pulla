<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { api, formatTime, type ChatSessionSummary } from "../api";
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
    <p class="hint tab-lead">{{ t("settings.usage.lead") }}</p>
    <p v-if="error" class="error">{{ error }}</p>

    <div class="usage-stat-grid">
      <article class="card-block usage-stat">
        <span class="muted">{{ t("settings.usage.totalInput") }}</span>
        <strong>{{ n(totals.input) }}</strong>
      </article>
      <article class="card-block usage-stat">
        <span class="muted">{{ t("settings.usage.totalOutput") }}</span>
        <strong>{{ n(totals.output) }}</strong>
      </article>
      <article class="card-block usage-stat">
        <span class="muted">{{ t("settings.usage.cacheTokens") }}</span>
        <strong>{{ n(totals.cache) }}</strong>
      </article>
      <article class="card-block usage-stat">
        <span class="muted">{{ t("settings.usage.activeChats") }}</span>
        <strong>{{ used.length }}</strong>
      </article>
    </div>

    <div v-if="loading" class="card-block empty-card">{{ t("settings.usage.loading") }}</div>
    <div v-else-if="!top.length" class="card-block empty-card">{{ t("settings.usage.empty") }}</div>
    <div v-else class="usage-card-grid">
      <RouterLink v-for="row in top" :key="row.id" class="card-block usage-session-card" :to="`/chat/${row.id}`">
        <div class="usage-card-top">
          <strong>{{ row.title || t("settings.usage.untitledChat") }}</strong>
          <span class="tag">{{ t("settings.usage.contextPct", { pct: Math.round(((row.usage?.ratio as number) || 0) * 100) }) }}</span>
        </div>
        <div class="usage-card-nums">
          <span>{{ t("settings.usage.input") }} <strong>{{ n(row.usage?.input_tokens) }}</strong></span>
          <span>{{ t("settings.usage.output") }} <strong>{{ n(row.usage?.output_tokens) }}</strong></span>
          <span class="muted" style="margin-left: auto">{{ formatTime(row.updated_at) }}</span>
        </div>
      </RouterLink>
    </div>
  </section>
</template>

<style scoped>
.usage-stat-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 18px;
}
@media (max-width: 1170px) {
  .usage-stat-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
.usage-stat {
  overflow-wrap: anywhere;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 14px 16px;
}
.usage-stat span {
  font-size: 12px;
}
.usage-stat strong {
  font-size: 19px;
  font-weight: 650;
}
.usage-card-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 300px), 1fr));
  gap: 12px;
}
.usage-session-card {
  display: grid;
  gap: 10px;
  padding: 14px 16px;
  text-decoration: none;
  color: inherit;
  transition: border-color 140ms, transform 140ms;
}
.usage-session-card:hover {
  border-color: #d4c8b6;
  transform: translateY(-1px);
}
.usage-card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.usage-card-top strong {
  font-size: 14px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.usage-card-nums {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 12.5px;
  color: var(--muted);
}
.usage-card-nums strong {
  color: var(--ink);
  font-weight: 600;
}
</style>
