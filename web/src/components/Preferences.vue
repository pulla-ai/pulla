<script setup lang="ts">
import { onMounted, ref } from "vue";
import {
  applyPrefs,
  getFont,
  getTheme,
  setFont,
  setTheme,
  setToolsOpenDefault,
  toolsOpenDefault,
  type FontPref,
  type ThemePref,
} from "../prefs";
import { t } from "../i18n";

const theme = ref<ThemePref>(getTheme());
const font = ref<FontPref>(getFont());
const toolsOpen = ref(toolsOpenDefault() ? "open" : "folded");

function saveTheme() {
  setTheme(theme.value);
}
function saveFont() {
  setFont(font.value);
}
function saveTools() {
  setToolsOpenDefault(toolsOpen.value === "open");
}

defineProps<{ embedded?: boolean }>();

onMounted(() => applyPrefs());
</script>

<template>
  <section :class="embedded ? 'settings-tab' : 'page'">
    <div v-if="!embedded" class="page-head">
      <div>
        <h1 class="title">{{ t("settings.prefs.title") }}</h1>
      </div>
    </div>
    <p class="hint tab-lead">{{ t("settings.prefs.lead") }}</p>
    <div class="settings-grid">
      <section class="card-block">
        <h2 class="card-title">{{ t("settings.prefs.themeTitle") }}</h2>
        <p class="hint">{{ t("settings.prefs.themeHint") }}</p>
        <label class="field">
          {{ t("settings.prefs.themeLabel") }}
          <select v-model="theme" @change="saveTheme">
            <option value="light">{{ t("settings.prefs.themeLight") }}</option>
            <option value="dark">{{ t("settings.prefs.themeDark") }}</option>
            <option value="system">{{ t("settings.prefs.themeSystem") }}</option>
          </select>
        </label>
      </section>
      <section class="card-block">
        <h2 class="card-title">{{ t("settings.prefs.fontTitle") }}</h2>
        <p class="hint">{{ t("settings.prefs.fontHint") }}</p>
        <label class="field">
          {{ t("settings.prefs.fontLabel") }}
          <select v-model="font" @change="saveFont">
            <option value="small">{{ t("settings.prefs.fontSmall") }}</option>
            <option value="medium">{{ t("settings.prefs.fontMedium") }}</option>
            <option value="large">{{ t("settings.prefs.fontLarge") }}</option>
          </select>
        </label>
      </section>
      <section class="card-block">
        <h2 class="card-title">{{ t("settings.prefs.toolsTitle") }}</h2>
        <p class="hint">{{ t("settings.prefs.toolsHint") }}</p>
        <label class="field">
          {{ t("settings.prefs.toolsLabel") }}
          <select v-model="toolsOpen" @change="saveTools">
            <option value="folded">{{ t("settings.prefs.toolsFolded") }}</option>
            <option value="open">{{ t("settings.prefs.toolsOpen") }}</option>
          </select>
        </label>
      </section>
    </div>
  </section>
</template>
