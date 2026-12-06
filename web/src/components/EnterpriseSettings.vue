<script setup lang="ts">
import { computed } from "vue";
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
}));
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
    <div class="settings-content"><ModelPresets v-if="route.query.tab === 'model'" scope="enterprise" @changed="emit('modelChange')" /><MemberDirectory v-else :group-mode="route.query.tab === 'groups'"/></div>
  </div>
</section></template>
