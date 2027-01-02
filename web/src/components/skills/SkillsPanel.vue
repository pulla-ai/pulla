<script setup lang="ts">
import { defineAsyncComponent, onMounted, ref, onBeforeUnmount, watch } from "vue";
import { api, type AccountSkill, type EnterpriseSkill } from "../../api";
import { skillsApi, submissionLabel, type SkillSubmission } from "../../skillsApi";
import { t } from "../../i18n";
import ConfirmButton from "../ConfirmButton.vue";
import NavIcon from "../NavIcon.vue";
const SkillEditor = defineAsyncComponent(() => import("./SkillEditor.vue"));

const skills = ref<(AccountSkill & { file_count?: number; unavailable?: boolean; reason?: string })[]>([]);
const catalog = ref<EnterpriseSkill[]>([]);
const submissions = ref<SkillSubmission[]>([]);
const catalogOpen = ref(false);
const enterpriseDetail = ref("");
const editing = ref("");
const error = ref("");
const notice = ref("");
const skillForm = ref({ name: "", title: "", body: "" });
const zipFile = ref<File | null>(null);
const zipName = ref("");
const zipOverwrite = ref(false);
const git = ref({ url: "", ref: "", subdir: "", name: "", overwrite: false });
const importing = ref(false);
const addMode = ref<"write" | "zip" | "git">("write");
const showAddModal = ref(false);
function onAddSkillWindowKeydown(event: KeyboardEvent) {
  if (event.key === "Escape" && showAddModal.value) showAddModal.value = false;
}
if (typeof window !== "undefined") {
  window.addEventListener("keydown", onAddSkillWindowKeydown);
}
onBeforeUnmount(() => {
  if (typeof window !== "undefined") window.removeEventListener("keydown", onAddSkillWindowKeydown);
});

function openAddModal(mode: "write" | "zip" | "git" = "write") {
  addMode.value = mode;
  error.value = "";
  showAddModal.value = true;
}

function fail(item: unknown, fallback: string) {
  error.value = item instanceof Error ? item.message : fallback;
}

async function load() {
  error.value = "";
  try {
    skills.value = (await api.mySkills()).skills;
    catalog.value = (await api.catalogSkills()).skills;
    submissions.value = (await skillsApi.mySubmissions()).submissions;
  } catch (item) {
    fail(item, t("admin.loadFailed"));
  }
}

async function saveSkill() {
  const trimmedName = skillForm.value.name.trim();
  if (skills.value.some((s) => s.name === trimmedName && s.source === "personal")) {
    error.value = t("skill.nameExists");
    return;
  }
  try {
    error.value = "";
    const saved = await api.saveSkill(skillForm.value);
    skillForm.value = { name: "", title: "", body: "" };
    showAddModal.value = false;
    await load();
    editing.value = saved.name;
  } catch (item) {
    fail(item, t("admin.saveFailed"));
  }
}

async function install(name: string, follow = true, version?: number) {
  try {
    await api.installSkill(name, version ? { version } : { follow });
    await load();
  } catch (item) {
    fail(item, t("skill.installFailed"));
  }
}

async function fork(item: EnterpriseSkill) {
  const mine = skills.value.find((s) => s.name === item.name);
  let newName = "";
  if (item.mandatory || (mine && mine.source === "personal")) {
    const promptText = item.mandatory
      ? t("skill.forkMandatoryPrompt", { name: item.name })
      : t("skill.forkPersonalExistsPrompt", { name: item.name });
    newName = (window.prompt(promptText, `${item.name}-mine`) || "").trim();
    if (!newName) return;
  }
  try {
    const forked = await skillsApi.fork(item.name, { new_name: newName || undefined, overwrite: !newName });
    notice.value = t("skill.forkedNotice", { source: item.name, version: item.current_version ?? "", target: forked.name });
    await load();
    editing.value = forked.name;
  } catch (e) {
    fail(e, t("skill.forkFailed"));
  }
}

async function toggleSkill(item: AccountSkill) {
  if (item.enabled) await api.disableSkill(item.name);
  else await api.enableSkill(item.name);
  await load();
}

async function dropSkill(name: string) {
  await api.uninstallSkill(name);
  if (editing.value === name) editing.value = "";
  await load();
}

function pickZip(event: Event) {
  zipFile.value = (event.target as HTMLInputElement).files?.[0] || null;
}

function showImported(result: { name: string; skipped?: { path: string; reason: string }[] }) {
  const skipped = result.skipped?.length
    ? t("skill.importedSkipped", { paths: result.skipped.map((s) => s.path).join(t("admin.listSep")), reason: result.skipped[0].reason })
    : "";
  notice.value = t("skill.importedNotice", { name: result.name, skipped });
  editing.value = result.name;
}

async function importZip() {
  if (!zipFile.value) {
    error.value = t("skill.errSelectZip");
    return;
  }
  importing.value = true;
  error.value = "";
  try {
    const result = await skillsApi.importZip(zipFile.value, zipName.value.trim(), zipOverwrite.value);
    zipFile.value = null;
    zipName.value = "";
    showAddModal.value = false;
    await load();
    showImported(result);
  } catch (item) {
    fail(item, t("skill.importFailed"));
  } finally {
    importing.value = false;
  }
}

async function importGit() {
  importing.value = true;
  error.value = "";
  try {
    const result = await skillsApi.importGit({ ...git.value });
    git.value = { url: "", ref: "", subdir: "", name: "", overwrite: false };
    showAddModal.value = false;
    await load();
    showImported(result);
  } catch (item) {
    fail(item, t("skill.importFailed"));
  } finally {
    importing.value = false;
  }
}

async function withdraw(id: string) {
  await skillsApi.withdraw(id);
  await load();
}

function sourceLabel(item: AccountSkill) {
  if (item.mandatory) return t("skill.sourceMandatory");
  if (item.source === "enterprise") return item.follow_latest ? t("skill.sourceFollowLatest") : t("skill.sourcePinned");
  return item.forked_from ? t("skill.sourcePersonalFork", { from: item.forked_from }) : t("skill.sourcePersonal");
}

onMounted(load);
</script>

<template>
  <div class="page-stack skills-panel">
    <p v-if="error && !showAddModal" class="error">{{ error }}</p>
    <p v-if="notice" class="notice-bar">{{ notice }}</p>

    <div class="section-block">
      <div class="section-head">
        <div>
          <h2 class="section-title">{{ t("skill.mySkillsTitle") }}</h2>
        </div>
        <button class="btn primary" type="button" @click="openAddModal('write')">{{ t("skill.newSkillBtn") }}</button>
      </div>

      <div v-if="!skills.length" class="card-block empty-card">
        <strong>{{ t("skill.emptyMyTitle") }}</strong>
        <p class="hint">{{ t("skill.emptyMyHint") }}</p>
      </div>
      <div v-else class="list-surface skills-list">
        <article
          v-for="item in skills"
          :key="item.name"
          class="list-surface-row skill-row"
          :class="{ 'skill-editing': editing === item.name, 'is-disabled': !item.enabled }"
        >
          <header class="skill-row-head">
            <div class="skill-row-ident">
              <h3 class="skill-row-title"><button class="resource-title" type="button" @click="editing = item.name">{{ item.title || item.name }}</button></h3>
              <div class="entity-meta">
                <span>{{ sourceLabel(item) }}</span>
                <template v-if="item.version">
                  <span class="dot-sep">·</span>
                  <span>v{{ item.version }}</span>
                </template>
                <template v-if="item.file_count">
                  <span class="dot-sep">·</span>
                  <span>{{ t("skill.attachedFiles", { count: item.file_count }) }}</span>
                </template>
                <template v-if="item.usage_count">
                  <span class="dot-sep">·</span>
                  <span v-if="item.completed_orders">{{ t("skill.completedCount", { count: item.completed_orders }) }}</span>
                  <span v-else>{{ t("skill.usageCount", { count: item.usage_count }) }}</span>
                </template>
              </div>
            </div>
            <span class="status-chip" :class="item.enabled ? 'st-done' : 'st-disabled'">
              <i class="status-dot" />{{ item.enabled ? t("admin.enabled") : t("admin.disabled") }}
            </span>
          </header>

          <p class="card-desc">{{ item.description || item.name }}</p>
          <div v-if="item.unavailable" class="error">{{ item.reason }}</div>

          <footer class="skill-row-foot">
            <span class="entity-foot-meta">{{ item.name }}</span>
            <div class="toolbar">
              <button
                class="btn soft compact"
                type="button"
                @click="editing = editing === item.name ? '' : item.name"
              >
                {{ editing === item.name ? t("admin.collapse") : item.source === "personal" && !item.mandatory ? t("skill.viewOrEdit") : t("admin.view") }}
              </button>
              <button v-if="!item.mandatory" class="btn ghost compact" type="button" @click="toggleSkill(item)">
                {{ item.enabled ? t("admin.disable") : t("admin.enable") }}
              </button>
              <ConfirmButton
                v-if="!item.mandatory"
                :label="t('admin.remove')"
                :confirm-text="t('admin.confirmRemove')"
                :cancel-text="t('admin.cancel')"
                :message="t('skill.removeConfirm', { name: item.title || item.name })"
                @confirm="dropSkill(item.name)"
              />
            </div>
          </footer>
        </article>
      </div>
    </div>

    <SkillEditor
      v-if="editing"
      :key="editing"
      :name="editing"
      @changed="load"
      @close="editing = ''"
      @renamed="
        (n) => {
          load();
          editing = n;
        }
      "
    />

    <section v-if="submissions.length" class="card-block">
      <h2 class="title">{{ t("skill.mySubmissionsTitle") }}</h2>
      <div v-for="item in submissions" :key="item.id" class="slot-card">
        <div class="meta">
          <strong>{{ item.name }} → {{ item.target_name }}</strong>
          <span class="tag">{{ submissionLabel(item.status) }}<template v-if="item.published_version"> v{{ item.published_version }}</template></span>
        </div>
        <p v-if="item.note" class="hint">{{ item.note }}</p>
        <p v-if="item.review_note" class="muted">{{ t("skill.reviewNoteLabel", { note: item.review_note }) }}</p>
        <button v-if="item.status === 'pending'" class="btn ghost compact" type="button" @click="withdraw(item.id)">{{ t("skill.withdrawBtn") }}</button>
      </div>
    </section>

    <section class="section-block catalog-section">
      <button class="catalog-toggle" type="button" :aria-expanded="catalogOpen" aria-controls="enterprise-skill-catalog" @click="catalogOpen = !catalogOpen">
        <span>
          <strong class="section-title">{{ t("skill.poolTitle") }} <small>{{ catalog.length }}</small></strong>
        </span>
        <span class="catalog-toggle-label">{{ catalogOpen ? t("admin.collapse") : t("admin.expand") }} <span aria-hidden="true">{{ catalogOpen ? "−" : "+" }}</span></span>
      </button>
      <div v-if="catalogOpen" id="enterprise-skill-catalog" class="catalog-content">
      <div v-if="!catalog.length" class="card-block empty-card">{{ t("skill.emptyCatalog") }}</div>
      <div v-else class="list-surface skills-list">
        <article v-for="item in catalog" :key="item.name" class="list-surface-row skill-row">
          <header class="skill-row-head">
            <div class="skill-row-ident">
              <h3 class="skill-row-title"><button class="resource-title" type="button" @click="enterpriseDetail = item.name">{{ item.title || item.name }}</button></h3>
              <div class="entity-meta">
                <span>{{ item.name }}</span>
                <template v-if="item.usage_count">
                  <span class="dot-sep">·</span>
                  <span v-if="item.completed_orders">{{ t("skill.completedCount", { count: item.completed_orders }) }}</span>
                  <span v-else>{{ t("skill.usageCount", { count: item.usage_count }) }}</span>
                </template>
              </div>
            </div>
            <span class="pill" :class="item.mandatory ? 'published' : ''">
              {{ item.mandatory ? t("skill.mandatoryVersion", { version: item.current_version ?? "" }) : `v${item.current_version}` }}
            </span>
          </header>
          <p class="card-desc">{{ item.description || t("skill.noSummary") }}</p>
          <footer class="skill-row-foot">
            <span />
            <div class="toolbar wrap">
              <button class="btn ghost compact" type="button" @click="enterpriseDetail = item.name">{{ t("admin.viewDetail") }}</button>
              <button class="btn soft compact" type="button" @click="install(item.name, true)">{{ t("skill.followLatestBtn") }}</button>
              <button v-if="item.current_version" class="btn ghost compact" type="button" @click="install(item.name, false, item.current_version)">{{ t("skill.pinCurrentBtn") }}</button>
              <button class="btn ghost compact" type="button" :title="t('skill.forkToPersonalTitle')" @click="fork(item)">{{ t("skill.forkToPersonalBtn") }}</button>
              <button class="btn ghost compact" type="button" @click="skillsApi.exportEnterprise(item.name, item.current_version || undefined).catch((e) => fail(e, t('skill.exportFailed')))">{{ t("admin.export") }}</button>
            </div>
          </footer>
        </article>
      </div>
      </div>
    </section>
    <SkillEditor v-if="enterpriseDetail" :name="enterpriseDetail" enterprise @close="enterpriseDetail = ''" @changed="load" @renamed="(name) => { enterpriseDetail = ''; editing = name; }" />

    <div v-if="showAddModal" class="modal-mask" role="dialog" aria-modal="true" :aria-label="t('skill.addModalAria')" @click.self="showAddModal = false" @keydown.escape="showAddModal = false">
      <div class="modal-panel">
        <header class="modal-head">
          <h3 class="modal-title">{{ t("skill.addModalTitle") }}</h3>
          <button class="btn ghost icon-btn" type="button" :aria-label="t('admin.close')" @click="showAddModal = false"><NavIcon name="close" :size="15" /></button>
        </header>
        <div class="modal-body">
          <div class="segmented mode-tabs">
            <button class="seg-btn" :class="{ active: addMode === 'write' }" type="button" @click="addMode = 'write'">{{ t("skill.modeWrite") }}</button>
            <button class="seg-btn" :class="{ active: addMode === 'zip' }" type="button" @click="addMode = 'zip'">{{ t("skill.modeZip") }}</button>
            <button class="seg-btn" :class="{ active: addMode === 'git' }" type="button" @click="addMode = 'git'">{{ t("skill.modeGit") }}</button>
          </div>
          <p v-if="error" class="error">{{ error }}</p>
          <template v-if="addMode === 'write'">
            <div class="form-grid-2">
              <label class="field">{{ t("skill.fieldName") }} <input v-model="skillForm.name" :placeholder="t('skill.fieldNamePlaceholder')" /></label>
              <label class="field">{{ t("skill.fieldTitle") }} <input v-model="skillForm.title" :placeholder="t('skill.writeTitlePlaceholder')" /></label>
            </div>
            <label class="field">{{ t("skill.fieldBody") }} <textarea v-model="skillForm.body" rows="9" :placeholder="t('skill.writeBodyPlaceholder')"></textarea></label>
          </template>
          <template v-else-if="addMode === 'zip'">
            <p class="hint">{{ t("skill.zipHint") }}</p>
            <label class="btn file-choice">{{ t("skill.chooseZip") }}<input type="file" accept=".zip,application/zip" @change="pickZip" /></label><small v-if="zipFile">{{ zipFile.name }}</small>
            <label class="field">{{ t("skill.zipNameLabel") }} <input v-model="zipName" placeholder="my-skill" /></label>
            <label class="check-row"><input v-model="zipOverwrite" type="checkbox" /> <span>{{ t("skill.overwriteSameName") }}</span></label>
          </template>
          <template v-else>
            <p class="hint">{{ t("skill.gitHint") }}</p>
            <label class="field">{{ t("skill.gitUrlLabel") }} <input v-model="git.url" placeholder="https://github.com/org/skills.git" /></label>
            <div class="form-grid-2">
              <label class="field">{{ t("skill.gitRefLabel") }} <input v-model="git.ref" placeholder="main" /></label>
              <label class="field">{{ t("skill.gitSubdirLabel") }} <input v-model="git.subdir" placeholder="skills/pdf" /></label>
            </div>
            <label class="field">{{ t("skill.gitNameLabel") }} <input v-model="git.name" placeholder="pdf" /></label>
            <label class="check-row"><input v-model="git.overwrite" type="checkbox" /> <span>{{ t("skill.overwriteSameName") }}</span></label>
          </template>
        </div>
        <footer class="modal-foot">
          <button class="btn ghost" @click="showAddModal = false">{{ t("admin.cancel") }}</button>
          <button v-if="addMode === 'write'" class="btn primary" type="button" :disabled="!skillForm.name.trim() || !skillForm.body.trim()" @click="saveSkill">{{ t("skill.saveToMySkills") }}</button>
          <button v-if="addMode === 'zip'" class="btn primary" type="button" :disabled="importing || !zipFile" @click="importZip">{{ importing ? t("skill.importing") : t("skill.importBtn") }}</button>
          <button v-if="addMode === 'git'" class="btn primary" type="button" :disabled="importing || !git.url" @click="importGit">{{ importing ? t("skill.fetching") : t("skill.importBtn") }}</button>
        </footer>
      </div>
    </div>
  </div>
</template>

<style scoped>
.skill-row { display: grid; gap: 8px; }
.skill-row.skill-editing { background: #fffcf7; }
.skill-row.is-disabled { opacity: 0.72; }
.skill-row-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px 12px; flex-wrap: wrap; }
.skill-row-ident { display: flex; align-items: center; gap: 6px 10px; flex-wrap: wrap; min-width: 0; flex: 1 1 auto; }
.skill-row-title { margin: 0; font-size: 15px; font-weight: 600; line-height: 1.35; }
.skill-row-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px 12px; flex-wrap: wrap; padding-top: 2px; }
.card-desc { margin: 0; max-width: 72ch; font-size: 13px; line-height: 1.55; color: var(--muted); }
</style>
