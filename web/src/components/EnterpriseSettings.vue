<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { executionApi } from "../api";
import { useRoute } from "vue-router";
import { t } from "../i18n";
import ModelPresets from "./ModelPresets.vue";
import MemberDirectory from "./MemberDirectory.vue";
const route = useRoute();
const emit = defineEmits<{ modelChange: [] }>();
const tabs = computed(() => ({
  members: t("admin.tabMembers"),
  groups: t("admin.tabGroups"),
  model: t("admin.tabModel"),
  execution: t("chat.mode.title"),
}));
const enabled = ref<boolean | null>(null);
const saving = ref(false);
const error = ref("");
watch(() => route.query.tab, async tab => {
  if (tab !== "execution") return;
  error.value = "";
  try { enabled.value = (await executionApi.preferences()).allow_full_auto; }
  catch (e) { error.value = e instanceof Error ? e.message : String(e); }
}, { immediate: true });
async function toggle() {
  if (enabled.value === null || saving.value) return;
  saving.value = true;
  error.value = "";
  try {
    enabled.value = (await executionApi.enterprise(!enabled.value)).allow_full_auto;
    localStorage.setItem("pulla.execution.updated", String(Date.now()));
  } catch (e) { error.value = e instanceof Error ? e.message : String(e); }
  finally { saving.value = false; }
}
</script>
<template><section class="page page-narrow settings-page">
  <header class="page-head">
    <div>
      <h1 class="page-title">{{ t("admin.settingsTitle") }}</h1>
      <p class="page-sub">{{ t("admin.settingsSubtitle") }}</p>
    </div>
  </header>
  <div class="settings-layout">
    <nav class="settings-nav" :aria-label="t('admin.settingsNavAria')"><RouterLink v-for="(label,id) in tabs" :key="id" class="settings-nav-item" :class="{active: (route.query.tab || 'members') === id}" :to="{path:'/admin/settings', query:{tab:id}}">{{ label }}</RouterLink></nav>
    <div class="settings-content">
      <ModelPresets v-if="route.query.tab === 'model'" scope="enterprise" @changed="emit('modelChange')" />
      <section v-else-if="route.query.tab === 'execution'" class="card-block execution-policy">
        <div class="policy-row">
          <div class="policy-copy">
            <div class="policy-title-line">
              <h2>{{ t("chat.mode.enterpriseTitle") }}</h2>
              <span v-if="enabled !== null" class="policy-badge" :class="{ on: enabled }">
                {{ t(enabled ? "chat.mode.enabled" : "chat.mode.off") }}
              </span>
            </div>
            <p class="muted">{{ t("chat.mode.enterpriseHint") }}</p>
          </div>
          <button
            class="btn"
            :class="enabled ? 'primary' : 'ghost'"
            type="button"
            role="switch"
            :aria-checked="enabled === true"
            :aria-label="t('chat.mode.enterpriseTitle')"
            :disabled="enabled === null || saving"
            @click="toggle"
          >
            {{ enabled === null ? t("chat.loading") : t(enabled ? "chat.mode.enabled" : "chat.mode.off") }}
          </button>
        </div>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </section>
      <MemberDirectory v-else :group-mode="route.query.tab === 'groups'" />
    </div>
  </div>
</section></template>
<style scoped>
.execution-policy { padding: 20px 22px; }
.policy-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.policy-copy { flex: 1 1 260px; min-width: 0; }
.policy-title-line { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.execution-policy h2 { margin: 0; font-size: 15px; font-weight: 600; }
.execution-policy p { margin: 6px 0 0; font-size: 13px; line-height: 1.55; }
.policy-badge { font-size: 11.5px; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: #ece8e0; color: var(--muted); }
.policy-badge.on { background: #e6f3eb; color: #246134; }
</style>
