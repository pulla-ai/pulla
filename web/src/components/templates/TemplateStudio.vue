<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { api, formatTime, request, type TemplateDetail, type VersionInfo } from "../../api";
import { t } from "../../i18n";
import { designSession } from "../../workApi";
import MarkdownText from "../MarkdownText.vue";

const props = defineProps<{ templateId: string }>();
const router = useRouter();

const detail = ref<TemplateDetail>();
const versions = ref<VersionInfo[]>([]);
const error = ref("");
const busy = ref(false);
const friction = ref<{
  orders: number;
  steps: Record<
    string,
    { redo_rate: number; skip_rate: number; step_closed: number; failed_rate: number; pending_rate: number; fallback_rate?: number }
  >;
  redo_reasons?: { step: string; reason: string }[];
}>();
const version = ref(0);

const percent = (x: number) => `${(100 * (x || 0)).toFixed(1)}%`;

const stepRows = computed(() => {
  const map = friction.value?.steps || {};
  const slots = detail.value?.draft?.body?.slots || [];
  return Object.entries(map).map(([id, stat]) => ({
    id,
    label: slots.find((l) => l.id === id)?.label || id,
    ...stat,
  }));
});

async function loadFriction() {
  if (!version.value) return;
  try {
    friction.value = await request("/api/templates/" + props.templateId + "/friction?version=" + version.value);
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  }
}

watch(
  () => props.templateId,
  async (id) => {
    error.value = "";
    try {
      detail.value = await api.getTemplate(id);
      versions.value = (await api.versions(id)).versions;
      version.value = detail.value.current_version || versions.value[0]?.version || 0;
      await loadFriction();
    } catch (e) {
      error.value = e instanceof Error ? e.message : String(e);
    }
  },
  { immediate: true },
);

async function nextVersion() {
  busy.value = true;
  error.value = "";
  try {
    await router.push(await designSession(props.templateId, version.value, true));
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="page versions-page">
    <div class="crumb-row">
      <RouterLink class="btn ghost compact" to="/admin/templates">{{ t("studio.shell.backToTemplates") }}</RouterLink>
      <RouterLink class="btn ghost compact" :to="'/admin/templates/' + templateId">{{ t("studio.versions.openStudio") }}</RouterLink>
    </div>

    <div class="page-head">
      <div>
        <h1 class="title">{{ t("studio.versions.pageTitle", { title: detail?.title || t("studio.common.templates") }) }}</h1>
      </div>
      <div v-if="versions.length" class="toolbar">
        <select v-model="version" :aria-label="t('studio.versions.selectVersionAria')" @change="loadFriction">
          <option v-for="v in versions" :key="v.version" :value="v.version">{{ t("studio.versions.versionOption", { version: v.version }) }}</option>
        </select>
        <button class="btn primary" type="button" :disabled="busy" @click="nextVersion">
          {{ t("studio.versions.draftNextBtn") }}
        </button>
      </div>
    </div>

    <p v-if="error" class="error">{{ error }}</p>

    <template v-if="detail">
      <div v-if="!versions.length" class="card-block empty-card">
        <strong>{{ t("studio.versions.noVersionsTitle") }}</strong>
        <p class="hint">{{ t("studio.versions.noVersionsHint") }}</p>
      </div>

      <template v-else>
        <section class="section-block">
          <div class="section-head">
            <div class="section-title-inline">
              <h2 class="section-title">{{ t("studio.versions.stepStatsTitle", { version }) }}</h2>
              <span class="page-head-meta">{{ t("studio.versions.stepStatsSub", { count: friction?.orders || 0 }) }}</span>
            </div>
          </div>

          <div v-if="!friction?.orders || !stepRows.length" class="card-block empty-card">
            {{ t("studio.versions.noFrictionHint") }}
          </div>

          <div v-else class="friction-grid">
            <article v-for="row in stepRows" :key="row.id" class="card-block friction-card">
              <header class="friction-head">
                <strong>{{ row.label }}</strong>
                <span v-if="row.step_closed" class="tag">{{ t("studio.versions.stepClosed", { count: row.step_closed }) }}</span>
              </header>
              <div class="metric-rows">
                <div class="metric-row">
                  <span class="muted">{{ t("studio.versions.redoRate") }}</span>
                  <span class="metric-bar"><i :style="{ width: Math.min(100, row.redo_rate * 100) + '%' }" /></span>
                  <strong>{{ percent(row.redo_rate) }}</strong>
                </div>
                <div class="metric-row">
                  <span class="muted">{{ t("studio.versions.skipRate") }}</span>
                  <span class="metric-bar soft"><i :style="{ width: Math.min(100, row.skip_rate * 100) + '%' }" /></span>
                  <strong>{{ percent(row.skip_rate) }}</strong>
                </div>
                <div v-if="row.fallback_rate && row.fallback_rate > 0" class="metric-row">
                  <span class="muted">{{ t("studio.versions.fallbackRate") }}</span>
                  <span class="metric-bar fallback"><i :style="{ width: Math.min(100, row.fallback_rate * 100) + '%' }" /></span>
                  <strong>{{ percent(row.fallback_rate) }}</strong>
                </div>
                <div v-if="row.failed_rate || row.pending_rate" class="metric-meta muted">
                  {{ t("studio.versions.actionMeta", { failed: percent(row.failed_rate), pending: percent(row.pending_rate) }) }}
                </div>
              </div>
            </article>
          </div>
        </section>

        <section class="section-block">
          <div class="section-head">
            <div>
              <h2 class="section-title">{{ t("studio.versions.historyTitle") }}</h2>
            </div>
          </div>

          <div class="version-grid">
            <article v-for="item in versions" :key="item.ref" class="card-block version-card">
              <div class="version-head">
                <strong>v{{ item.version }}</strong>
                <span v-if="item.is_current" class="pill published">{{ t("studio.versions.currentBadge") }}</span>
                <span class="muted" style="margin-left: auto; font-size: 12px">{{ item.ref }}</span>
              </div>
              <div class="version-meta muted">
                <span>{{ t("studio.versions.publishedAt", { time: formatTime(item.published_at) }) }}</span>
                <span>·</span>
                <span>{{ t("studio.versions.publishedBy", { actor: item.published_by }) }}</span>
              </div>
              <div class="version-foot">
                <span class="tag">{{ t("studio.versions.orderCount", { count: item.order_count }) }}</span>
              </div>
            </article>
          </div>
        </section>
      </template>

      <details v-if="detail.turns?.length" class="card-block early-turns">
        <summary>{{ t("studio.versions.earlyTurns", { count: detail.turns.length }) }}</summary>
        <div class="turns-list">
          <div v-for="turn in detail.turns" :key="turn.seq" class="message" :class="turn.role">
            <MarkdownText :source="turn.body.text || ''" />
          </div>
        </div>
      </details>
    </template>
  </section>
</template>

<style scoped>
.crumb-row {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 10px;
}
.friction-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 14px;
}
.friction-card {
  display: grid;
  gap: 12px;
}
.friction-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.metric-rows {
  display: grid;
  gap: 8px;
}
.metric-row {
  display: grid;
  grid-template-columns: minmax(84px, auto) minmax(0, 1fr) 48px;
  gap: 8px;
  align-items: center;
  font-size: 12.5px;
}
.metric-row strong {
  text-align: right;
  font-weight: 600;
}
.section-title-inline {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}
.metric-bar {
  height: 5px;
  border-radius: 3px;
  background: #efeae0;
  overflow: hidden;
}
.metric-bar i {
  display: block;
  height: 100%;
  border-radius: 3px;
  background: var(--confirm, #b86c0e);
}
.metric-bar.soft i {
  background: var(--pending, #2d5f7c);
}
.metric-bar.fallback i {
  background: #b96b14;
}
.metric-meta {
  font-size: 12px;
}
.version-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 14px;
}
.version-card {
  display: grid;
  gap: 8px;
}
.version-head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.version-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12.5px;
}
.early-turns {
  margin-top: 20px;
}
.early-turns summary {
  cursor: pointer;
  font-weight: 500;
  font-size: 13.5px;
}
.turns-list {
  margin-top: 12px;
  display: grid;
  gap: 10px;
}
</style>
