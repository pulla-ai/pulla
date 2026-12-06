<script setup lang="ts">
import { computed } from "vue";
import { highlightHtml, renderMarkdown } from "../markdown";
import { locale, t } from "../i18n";

const props = defineProps<{ source?: string; highlight?: string }>();
const html = computed(() => {
  void locale.value;
  return highlightHtml(renderMarkdown(props.source || ""), props.highlight || "");
});

async function onClick(event: MouseEvent | KeyboardEvent) {
  const target = event.target as HTMLElement | null;
  const button = target?.closest("[data-copy]") as HTMLElement | null;
  if (!button) return;
  const code = button.closest(".code-block")?.querySelector("code");
  if (!code) return;
  try {
    await navigator.clipboard.writeText(code.textContent || "");
    button.textContent = t("chat.copied");
  } catch {
    button.textContent = t("chat.copyFailed");
  }
  setTimeout(() => {
    button.textContent = t("chat.copy");
  }, 1500);
}
</script>

<template>
  <div class="md" v-html="html" @click="onClick" @keydown.enter="onClick"></div>
</template>
