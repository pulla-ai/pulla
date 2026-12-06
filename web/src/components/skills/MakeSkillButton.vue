<script setup lang="ts">
import { ref } from "vue";
import { skillsApi, type SkillDraft } from "../../skillsApi";
import { t } from "../../i18n";

/** One-click "沉淀为技能": draft a personal SKILL.md from this conversation, review, then save. */
const props = defineProps<{ sessionId: string }>();
const open = ref(false);
const loading = ref(false);
const saving = ref(false);
const hint = ref("");
const draft = ref<SkillDraft | null>(null);
const form = ref({ name: "", body: "" });
const error = ref("");
const done = ref("");
const confirmOverwrite = ref(false);

async function generate() {
  loading.value = true;
  error.value = "";
  done.value = "";
  try {
    draft.value = await skillsApi.makeSkill(props.sessionId, { hint: hint.value.trim() });
    form.value = { name: draft.value.name, body: draft.value.body };
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("skill.generateFailed");
  } finally {
    loading.value = false;
  }
}

function start() {
  open.value = true;
  draft.value = null;
  done.value = "";
  confirmOverwrite.value = false;
  if (!loading.value) generate();
}

async function save(overwrite = false) {
  saving.value = true;
  error.value = "";
  try {
    if (!overwrite) {
      try {
        await skillsApi.detail(form.value.name);
        confirmOverwrite.value = true;
        return;
      } catch {
        /* not found: fine */
      }
    }
    confirmOverwrite.value = false;
    const saved = await skillsApi.create({ name: form.value.name, body: form.value.body });
    done.value = t("skill.makeSkillSaved", { name: saved.name });
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("admin.saveFailed");
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <button class="btn ghost" type="button" :title="t('skill.makeSkillBtnTitle')" @click="start">{{ t("skill.makeSkillBtn") }}</button>
  <Teleport to="body">
    <div v-if="open" class="make-skill-mask" @click.self="open = false">
      <div class="make-skill card-block" role="dialog" :aria-label="t('skill.makeSkillModalTitle')">
        <div class="make-skill-head">
          <strong>{{ t("skill.makeSkillModalTitle") }}</strong>
          <button class="btn ghost compact" type="button" @click="open = false">{{ t("admin.close") }}</button>
        </div>
        <label class="field">{{ t("skill.makeSkillFocusLabel") }}
          <input v-model="hint" :placeholder="t('skill.makeSkillFocusPlaceholder')" @keydown.enter.prevent="generate" />
        </label>
        <div class="toolbar">
          <button class="btn" type="button" :disabled="loading" @click="generate">{{ loading ? t("skill.generating") : draft ? t("skill.regenerate") : t("skill.generateDraft") }}</button>
        </div>
        <p v-if="draft?.warning" class="hint">{{ draft.warning }}</p>
        <p v-if="error" class="error">{{ error }}</p>
        <template v-if="draft">
          <label class="field">{{ t("skill.skillNameLabel") }} <input v-model="form.name" @input="confirmOverwrite = false" /></label>
          <label class="field">{{ t("skill.makeSkillBodyLabel") }}
            <textarea v-model="form.body" rows="16" spellcheck="false" class="make-skill-text"></textarea>
          </label>
          <div class="toolbar wrap">
            <button v-if="!confirmOverwrite" class="btn primary" type="button" :disabled="saving || !form.name || !form.body.trim()" @click="save()">{{ t("skill.saveToMySkills") }}</button>
            <div v-else class="overwrite-inline">
              <span>{{ t("skill.overwriteConfirm", { name: form.name }) }}</span>
              <button class="btn ghost compact" type="button" @click="confirmOverwrite = false">{{ t("admin.cancel") }}</button>
              <button class="btn danger compact" type="button" :disabled="saving" @click="save(true)">{{ t("skill.confirmOverwrite") }}</button>
            </div>
          </div>
        </template>
        <p v-if="done" class="hint">{{ done }}</p>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.make-skill-mask { position: fixed; inset: 0; background: rgba(0, 0, 0, 0.28); display: flex; align-items: center; justify-content: center; z-index: 50; padding: 16px; }
.make-skill { width: min(720px, 100%); max-height: 90vh; overflow: auto; }
.make-skill-head { display: flex; justify-content: space-between; align-items: center; }
.make-skill-text { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; }
.overwrite-inline { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding: 6px 10px; border-radius: 10px; border: 1px solid rgba(180, 55, 47, 0.28); background: #fdf6f5; font-size: 13px; }
</style>
