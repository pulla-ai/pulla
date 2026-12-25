<script setup lang="ts">
import { computed } from "vue";
import { t } from "../i18n";

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
const mod = isMac ? "⌘" : "Ctrl";
const groups = computed(() => [
  {
    id: "global",
    title: t("settings.shortcuts.groupGlobal"),
    items: [
      [`${mod} + K`, t("settings.shortcuts.cmdPalette")],
      ["Esc", t("settings.shortcuts.esc")],
    ],
  },
  {
    id: "input",
    title: t("settings.shortcuts.groupInput"),
    items: [
      ["Enter", t("settings.shortcuts.send")],
      ["Shift + Enter", t("settings.shortcuts.newline")],
      ["/", t("settings.shortcuts.slash")],
      ["@", t("settings.shortcuts.at")],
      ["↑ / ↓ · Enter", t("settings.shortcuts.arrows")],
      [`${mod} + V`, t("settings.shortcuts.paste")],
    ],
  },
]);
</script>

<template>
  <section class="settings-tab">
    <p class="hint tab-lead">{{ t("settings.shortcuts.lead") }}</p>
    <div class="settings-grid shortcut-grid">
      <section v-for="group in groups" :key="group.id" class="card-block">
        <h2 class="card-title">{{ group.title }}</h2>
        <dl class="shortcut-list">
          <template v-for="[keys, label] in group.items" :key="keys">
            <dt><kbd>{{ keys }}</kbd></dt>
            <dd>{{ label }}</dd>
          </template>
        </dl>
      </section>
    </div>
  </section>
</template>
