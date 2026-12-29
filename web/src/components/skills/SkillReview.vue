<script setup lang="ts">
import { nextTick, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { skillsApi, submissionLabel, type SkillSubmission } from "../../skillsApi";
import { t } from "../../i18n";

const emit = defineEmits<{ (e: "changed"): void; (e: "pending-count", count: number): void }>();
const status = ref("pending");
const items = ref<SkillSubmission[]>([]);
const viewing = ref<SkillSubmission | null>(null);
const note = ref("");
const error = ref("");
const route = useRoute();
const detail = ref<HTMLElement>();

async function load() {
  error.value = "";
  try {
    items.value = (await skillsApi.reviewQueue(status.value)).submissions;
    if (status.value === "pending") emit("pending-count", items.value.length);
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("admin.loadFailed");
  }
}

async function view(id: string) {
  try {
    viewing.value = await skillsApi.submission(id);
    note.value = "";
    await nextTick();
    detail.value?.focus();
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("skill.readSubmissionFailed");
  }
}

async function decide(approve: boolean) {
  if (!viewing.value) return;
  try {
    if (approve) await skillsApi.approve(viewing.value.id, note.value);
    else await skillsApi.reject(viewing.value.id, note.value);
    viewing.value = null;
    await load();
    emit("changed");
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("admin.actionFailed");
  }
}

onMounted(load);
watch(() => route.query.submission, id => {
  if (typeof id === "string" && id) void view(id);
}, { immediate: true });
defineExpose({ load });
</script>

<template>
  <section class="card-block review-section" :class="{ 'is-compact': !items.length && !viewing && !error }">
    <div class="skill-editor-head">
      <div class="review-head-main">
        <h2 class="review-title">{{ t("skill.reviewTitle") }}</h2>
        <span v-if="!items.length && !viewing && !error" class="review-empty-inline">{{ status ? t("skill.noSubmissionsStatus", { status: submissionLabel(status) }) : t("skill.noSubmissionsAll") }}</span>
      </div>
      <select v-model="status" class="review-status-select" @change="load">
        <option value="pending">{{ t("skill.subPending") }}</option>
        <option value="approved">{{ t("skill.subApproved") }}</option>
        <option value="rejected">{{ t("skill.subRejected") }}</option>
        <option value="">{{ t("admin.all") }}</option>
      </select>
    </div>
    <p v-if="error" class="error">{{ error }}</p>
    <p v-else-if="!items.length && viewing" class="muted">{{ status ? t("skill.noSubmissionsStatus", { status: submissionLabel(status) }) : t("skill.noSubmissionsAll") }}</p>
    <div v-for="item in items" :key="item.id" class="slot-card">
      <div class="meta">
        <strong>{{ item.title || item.name }}</strong>
        <span class="tag">{{ submissionLabel(item.status) }}</span>
      </div>
      <p class="hint">
        {{ t("skill.submissionLine", { actor: item.actor, name: item.name, target: item.target_name }) }}
        <template v-if="item.base_version"> · {{ t("skill.baseVersion", { version: item.base_version }) }}</template>
        <template v-if="item.current_version"> · {{ t("skill.currentVersion", { version: item.current_version }) }}</template>
        <span v-if="item.stale" class="error"> · {{ t("skill.staleWarning") }}</span>
      </p>
      <p v-if="item.note" class="muted">{{ t("skill.notePrefix", { note: item.note }) }}</p>
      <button class="btn ghost" type="button" @click="view(item.id)">{{ t("admin.view") }}</button>
    </div>
    <div v-if="viewing" ref="detail" class="slot-card" tabindex="-1">
      <strong>{{ viewing.name }} · SKILL.md</strong>
      <pre class="skill-preview">{{ viewing.body }}</pre>
      <p v-if="viewing.files?.length" class="muted">{{ t("skill.attachedFilesList", { files: viewing.files.map((f) => f.path).join(t("admin.listSep")) }) }}</p>
      <template v-if="viewing.status === 'pending'">
        <label class="field">{{ t("skill.reviewNoteField") }} <input v-model="note" :placeholder="t('admin.optional')" /></label>
        <div class="toolbar">
          <button class="btn primary" type="button" @click="decide(true)">{{ t("skill.approveAndPublish") }}</button>
          <button class="btn ghost danger" type="button" @click="decide(false)">{{ t("skill.rejectBtn") }}</button>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped>
.review-section.is-compact {
  padding: 10px 16px;
  background: rgba(255, 255, 255, 0.72);
}
.skill-editor-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.review-head-main { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; min-width: 0; }
.review-title { margin: 0; font-size: 14px; font-weight: 600; color: var(--ink); }
.review-empty-inline { font-size: 12.5px; color: var(--muted); }
.review-status-select { width: auto; min-width: 92px; height: 30px; padding: 0 8px; font-size: 12.5px; }
.skill-preview { white-space: pre-wrap; max-height: 320px; overflow: auto; font-size: 12px; background: var(--seal-soft); padding: 8px; border-radius: 8px; }
</style>
