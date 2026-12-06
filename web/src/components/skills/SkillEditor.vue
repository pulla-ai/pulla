<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { skillsApi, submissionLabel, type SkillDetail, type SkillFileContent } from "../../skillsApi";
import { t } from "../../i18n";
import ConfirmButton from "../ConfirmButton.vue";
import DetailDrawer from "../DetailDrawer.vue";
import MarkdownText from "../MarkdownText.vue";

const props = defineProps<{ name: string; enterprise?: boolean }>();
const emit = defineEmits<{ (e: "changed"): void; (e: "close"): void; (e: "renamed", name: string): void }>();

const detail = ref<SkillDetail | null>(null);
const current = ref("SKILL.md");
const opened = ref<SkillFileContent | null>(null);
const draft = ref("");
const busy = ref(false);
const error = ref("");
const notice = ref("");
const newPath = ref("references/");
const submitNote = ref("");
const showSubmit = ref(false);
const pendingSwitch = ref("");
const confirmClose = ref(false);
const view = ref<"preview" | "source" | "edit">("preview");
const loading = ref(true);
let readSequence = 0;
const canEdit = computed(() => Boolean(detail.value?.editable) && !props.enterprise);
const markdown = computed(() => /\.md$/i.test(current.value));
const preview = computed(() => current.value === "SKILL.md" ? draft.value.replace(/^---\r?\n[\s\S]*?\r?\n---(?:\r?\n|$)/, "") : draft.value);
function close() {
  if (busy.value) return;
  if (dirty.value) confirmClose.value = true;
  else emit("close");
}

const dirty = computed(() => opened.value?.text && draft.value !== opened.value.content);
const paths = computed(() => ["SKILL.md", ...(detail.value?.files || []).map((f) => f.path)]);
const latestSubmission = computed(() => detail.value?.submissions?.[0]);

function fail(item: unknown, fallback: string) {
  error.value = item instanceof Error ? item.message : fallback;
}

async function load(keep = false) {
  error.value = "";
  try {
    detail.value = props.enterprise
      ? { ...(await skillsApi.enterpriseDetail(props.name)), source: "enterprise", editable: false, submissions: [] }
      : await skillsApi.detail(props.name);
    if (!keep || !paths.value.includes(current.value)) current.value = "SKILL.md";
    await open(current.value, true);
  } catch (item) {
    fail(item, t("admin.loadFailed"));
    loading.value = false;
  }
}

async function open(path: string, force = false) {
  if (!force && (busy.value || (path === current.value && opened.value))) return;
  if (!force && path !== current.value && dirty.value) {
    pendingSwitch.value = path;
    return;
  }
  pendingSwitch.value = "";
  current.value = path;
  opened.value = null;
  loading.value = true;
  error.value = "";
  const sequence = ++readSequence;
  try {
    const file = props.enterprise
      ? await skillsApi.readEnterpriseFile(props.name, path, detail.value?.version)
      : await skillsApi.readFile(props.name, path);
    if (sequence !== readSequence) return;
    opened.value = file;
    draft.value = file.content;
  } catch (item) {
    if (sequence === readSequence) fail(item, t("skill.readFailed"));
  } finally {
    if (sequence === readSequence) loading.value = false;
  }
}

async function save() {
  if (!opened.value || !canEdit.value) return;
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    if (current.value === "SKILL.md") await skillsApi.save(props.name, draft.value, detail.value?.title || "");
    else await skillsApi.putFile(props.name, current.value, draft.value);
    notice.value = detail.value?.editable ? t("skill.savedNotice") : t("skill.savedForkNotice");
    await load(true);
    emit("changed");
  } catch (item) {
    fail(item, t("admin.saveFailed"));
  } finally {
    busy.value = false;
  }
}

async function addFile() {
  if (busy.value) return;
  if (dirty.value) { error.value = t("skill.saveBeforeNewFile"); return; }
  const path = newPath.value.trim();
  if (!path || path.endsWith("/")) {
    error.value = t("skill.enterFilename");
    return;
  }
  busy.value = true;
  try {
    await skillsApi.putFile(props.name, path, "");
    newPath.value = "references/";
    await load(true);
    await open(path, true);
    emit("changed");
  } catch (item) {
    fail(item, t("skill.createFileFailed"));
  } finally {
    busy.value = false;
  }
}

async function removeFile(path: string) {
  if (busy.value) return;
  if (dirty.value) { error.value = t("skill.saveBeforeDeleteFile"); return; }
  busy.value = true;
  try {
    await skillsApi.deleteFile(props.name, path);
    if (current.value === path) current.value = "SKILL.md";
    await load(true);
    emit("changed");
  } catch (item) {
    fail(item, t("admin.deleteFailed"));
  } finally {
    busy.value = false;
  }
}

async function forkPersonal() {
  const isMandatory = Boolean(detail.value?.mandatory);
  const promptText = isMandatory
    ? t("skill.forkEditorMandatoryPrompt")
    : t("skill.forkEditorPrompt");
  const target = window.prompt(promptText, isMandatory ? `${props.name}-mine` : "") ?? null;
  if (target === null) return;
  if (isMandatory && !target.trim()) return;
  try {
    const forked = await skillsApi.fork(props.name, { new_name: target.trim() || undefined, overwrite: !target.trim() });
    notice.value = t("skill.forkedSimpleNotice", { name: forked.name });
    emit("changed");
    if (props.enterprise || forked.name !== props.name) emit("renamed", forked.name);
    else await load();
  } catch (item) {
    fail(item, t("skill.forkFailed"));
  }
}

async function exportZip() {
  try {
    if (props.enterprise) await skillsApi.exportEnterprise(props.name, detail.value?.version || undefined);
    else await skillsApi.exportZip(props.name);
  } catch (item) {
    fail(item, t("skill.exportFailed"));
  }
}

async function submit() {
  if (busy.value || dirty.value) return;
  busy.value = true;
  try {
    await skillsApi.submit(props.name, submitNote.value);
    showSubmit.value = false;
    submitNote.value = "";
    notice.value = t("skill.submittedNotice");
    await load(true);
  } catch (item) {
    fail(item, t("skill.submitFailed"));
  } finally {
    busy.value = false;
  }
}

watch(() => [props.name, props.enterprise], () => { view.value = "preview"; opened.value = null; load(); }, { immediate: true });
</script>

<template>
  <DetailDrawer :title="detail?.title || name" :subtitle="`${name}${detail?.version ? ' · v' + detail.version : ''}`" :eyebrow="enterprise ? t('skill.enterpriseDetailEyebrow') : t('skill.detailEyebrow')" wide @close="close">
    <div class="skill-summary">
      <span class="pill" :class="canEdit ? '' : 'published'">{{ canEdit ? t("skill.badgePersonalEditable") : detail?.mandatory ? t("skill.badgeEnterpriseMandatory") : t("skill.badgeEnterpriseReadonly") }}</span>
      <span v-if="detail?.forked_from" class="muted">{{ t("skill.forkedFrom", { from: detail.forked_from }) }}</span>
      <p v-if="detail?.description" class="hint">{{ detail.description }}</p>
    </div>
    <p v-if="detail?.unavailable" class="error">{{ detail.reason }}</p>
    <p v-if="error" class="error">{{ error }}</p>
    <p v-if="notice" class="hint">{{ notice }}</p>
    <p v-if="latestSubmission" class="hint">
      {{ t("skill.latestSubmission") }}<span class="pill" :class="latestSubmission.status === 'approved' ? 'published' : 'disabled'">{{ submissionLabel(latestSubmission.status) }}</span>
      → {{ latestSubmission.target_name }}
      <template v-if="latestSubmission.published_version"> v{{ latestSubmission.published_version }}</template>
      <template v-if="latestSubmission.review_note">{{ t("skill.reviewNoteInline", { note: latestSubmission.review_note }) }}</template>
    </p>
    <p v-if="detail?.mandatory" class="hint">{{ t("skill.mandatoryHint") }}</p>
    <p v-else-if="detail && !canEdit" class="hint">{{ t("skill.enterpriseReadonlyHint") }}</p>

    <div class="skill-editor-body">
      <aside class="skill-files">
        <div
          v-for="path in paths"
          :key="path"
          class="skill-file"
          :class="{ on: path === current }"
        >
          <button type="button" class="skill-file-btn" :disabled="busy" @click="open(path)">{{ path }}</button>
          <ConfirmButton
            v-if="path !== 'SKILL.md' && canEdit"
            :label="t('skill.deleteShort')"
            btn-class="link-btn danger"
            :confirm-text="t('admin.confirmDelete')"
            :cancel-text="t('admin.cancel')"
            :message="t('skill.deleteFileConfirm', { path })"
            @confirm="removeFile(path)"
          />
        </div>
        <div v-if="canEdit" class="field">
          <input v-model="newPath" placeholder="references/notes.md" @keydown.enter.prevent="addFile" />
          <button class="btn ghost compact" type="button" :disabled="busy" @click="addFile">{{ t("skill.newFileBtn") }}</button>
        </div>
      </aside>
      <div class="skill-content">
        <div v-if="pendingSwitch" class="inline-switch-warn">
          <span>{{ t("skill.unsavedSwitchWarn", { path: pendingSwitch }) }}</span>
          <div class="toolbar">
            <button class="btn ghost compact" type="button" @click="pendingSwitch = ''">{{ t("skill.continueEditing") }}</button>
            <button class="btn danger compact" type="button" @click="open(pendingSwitch, true)">{{ t("skill.discardAndSwitch") }}</button>
          </div>
        </div>
        <p v-if="loading" class="muted" role="status">{{ t("skill.readingFile") }}</p>
        <template v-else-if="opened && opened.text">
          <div class="skill-content-bar">
            <strong>{{ current }}</strong>
            <div class="segmented" :aria-label="t('skill.viewModeAria')">
              <button class="seg-btn" :class="{ active: view === 'preview' }" :aria-pressed="view === 'preview'" @click="view = 'preview'">{{ t("skill.viewPreview") }}</button>
              <button class="seg-btn" :class="{ active: view === 'source' }" :aria-pressed="view === 'source'" @click="view = 'source'">{{ t("skill.viewSource") }}</button>
              <button v-if="canEdit" class="seg-btn" :class="{ active: view === 'edit' }" :aria-pressed="view === 'edit'" @click="view = 'edit'">{{ t("admin.edit") }}</button>
            </div>
          </div>
          <textarea v-if="view === 'edit' && canEdit" v-model="draft" :aria-label="t('skill.editFileAria', { path: current })" class="skill-textarea" rows="18" spellcheck="false"></textarea>
          <MarkdownText v-else-if="view === 'preview' && markdown" class="skill-preview" :source="preview || t('skill.emptyFile')" />
          <pre v-else class="skill-source">{{ draft || t("skill.emptyFile") }}</pre>
        </template>
        <p v-else-if="opened" class="muted">{{ t("skill.binaryFileHint", { size: opened.size }) }}</p>
      </div>
    </div>
    <template #footer>
    <div v-if="showSubmit" class="field">
      {{ t("skill.submitNoteLabel") }}
      <textarea v-model="submitNote" rows="2" :placeholder="t('skill.submitNotePlaceholder')"></textarea>
      <div class="toolbar"><button class="btn primary" type="button" :disabled="busy || Boolean(dirty)" @click="submit">{{ t("skill.submitReviewBtn") }}</button></div>
    </div>
    <div v-if="confirmClose && dirty" class="inline-switch-warn" role="alert">
      <span>{{ t("skill.unsavedCloseWarn") }}</span>
      <div class="toolbar"><button class="btn compact" @click="confirmClose = false">{{ t("skill.continueEditing") }}</button><button class="btn danger compact" @click="emit('close')">{{ t("skill.discardAndClose") }}</button></div>
    </div>
      <div class="skill-editor-actions">
        <div class="toolbar wrap">
          <button v-if="detail && !canEdit && !detail.unavailable" class="btn" type="button" @click="forkPersonal">{{ t("skill.forkToPersonalBtn") }}</button>
          <button class="btn ghost" type="button" :disabled="!detail" @click="exportZip">{{ t("skill.exportZip") }}</button>
          <button v-if="canEdit" class="btn ghost" type="button" :disabled="busy || Boolean(dirty)" @click="showSubmit = !showSubmit">{{ showSubmit ? t("skill.cancelSubmit") : t("skill.submitToEnterprise") }}</button>
        </div>
        <div v-if="canEdit" class="toolbar"><span v-if="dirty" class="muted">{{ t("skill.unsavedTag") }}</span><button class="btn primary" :disabled="busy || !dirty" @click="save">{{ busy ? t("skill.saving") : t("skill.saveChanges") }}</button></div>
      </div>
    </template>
  </DetailDrawer>
</template>

<style scoped>
.skill-summary { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; font-size: 12px; }
.skill-summary .hint { flex-basis: 100%; margin: 2px 0 12px; }
.skill-editor-actions, .skill-content-bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.skill-content { min-width: 0; }
.skill-content-bar { border-bottom: 1px solid var(--line); padding-bottom: 12px; margin-bottom: 16px; font-size: 12px; overflow-wrap: anywhere; }
.skill-preview { padding: 4px 0 24px; font-size: 14px; }
.skill-source { background: var(--paper); padding: 16px; border: 1px solid var(--line); border-radius: 10px; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; line-height: 1.7; }
.skill-content :deep(.md) { overflow-wrap: anywhere; }
.skill-content :deep(.md pre) { max-width: 100%; }
.skill-editor-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; flex-wrap: wrap; }
.skill-editor-body { display: grid; grid-template-columns: 190px minmax(0, 1fr); gap: 16px; margin-top: 12px; }
.skill-files { display: flex; flex-direction: column; gap: 4px; }
.skill-file {
  display: flex; justify-content: space-between; align-items: center; gap: 6px; border: 1px solid var(--line);
  background: transparent; border-radius: 8px; padding: 4px 8px; font-size: 13px; word-break: break-all;
}
.skill-file-btn {
  flex: 1; min-width: 0; text-align: left; border: 0; background: transparent; padding: 2px 0; cursor: pointer; font: inherit; color: inherit; word-break: break-all;
}
.skill-file.on { background: var(--seal-soft); }
.inline-switch-warn {
  display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px;
  padding: 10px 12px; margin-bottom: 10px; border-radius: 10px;
  border: 1px solid rgba(180, 55, 47, 0.25); background: #fdf6f5; font-size: 13px;
}
.skill-textarea { width: 100%; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; line-height: 1.5; box-sizing: border-box; }
@media (max-width: 720px) { .skill-editor-body { grid-template-columns: 1fr; } }
</style>
