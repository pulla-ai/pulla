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
    </div>
  </header>
  <div class="settings-layout">
    <nav class="settings-nav" :aria-label="t('admin.settingsNavAria')"><RouterLink v-for="(label,id) in tabs" :key="id" class="settings-nav-item" :class="{active: (route.query.tab || 'members') === id}" :to="{path:'/admin/settings', query:{tab:id}}">{{ label }}</RouterLink></nav>
    <div class="settings-content">
      <ModelPresets v-if="route.query.tab === 'model'" scope="enterprise" @changed="emit('modelChange')" />
      <section v-else-if="route.query.tab === 'execution'" class="card-block execution-policy">
        <div class="policy-row">
          <div class="policy-copy">
            <h2>{{ t("chat.mode.enterpriseTitle") }}</h2>
            <p class="muted">{{ t("chat.mode.enterpriseHint") }}</p>
          </div>
          <button
            class="policy-switch"
            :class="{ on: enabled === true }"
            type="button"
            role="switch"
            :aria-checked="enabled === true"
            :aria-label="t('chat.mode.enterpriseTitle')"
            :disabled="enabled === null || saving"
            @click="toggle"
          >
            <span class="policy-switch-track" aria-hidden="true"><span class="policy-switch-thumb" /></span>
            <span class="policy-switch-text">{{ enabled === null ? t("chat.loading") : t(enabled ? "chat.mode.enabled" : "chat.mode.off") }}</span>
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
.policy-row { display: flex; align-items: center; justify-content: space-between; gap: 20px; flex-wrap: wrap; }
.policy-copy { flex: 1 1 260px; min-width: 0; }
.execution-policy h2 { margin: 0; font-size: 15px; font-weight: 600; }
.execution-policy p { margin: 5px 0 0; font-size: 13px; line-height: 1.55; }
.policy-switch {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: 0;
  background: transparent;
  padding: 4px 2px;
  color: var(--muted);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  flex-shrink: 0;
}
.policy-switch:disabled { opacity: 0.5; cursor: not-allowed; }
.policy-switch.on { color: var(--ink); }
.policy-switch-track {
  position: relative;
  width: 34px;
  height: 20px;
  border-radius: 10px;
  background: var(--line-strong, #d5cbb9);
  transition: background-color 150ms ease;
}
.policy-switch.on .policy-switch-track { background: var(--good, #21663d); }
.policy-switch-thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 2px rgba(24, 21, 17, 0.22);
  transition: transform 150ms ease;
}
.policy-switch.on .policy-switch-thumb { transform: translateX(14px); }
</style>
