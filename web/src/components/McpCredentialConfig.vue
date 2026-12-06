<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { request } from "../api";
import { t } from "../i18n";

const props = defineProps<{ id: string }>();
const emit = defineEmits<{ prefix: [value: string] }>();
const setup = ref<{ token: string; endpoint: string | null }>();
const error = ref("");
const feedback = ref("");
const copyBody = ref<HTMLElement>();
const instructions = computed(() => t("mcpAccess.instructions"));
const endpoint = computed(() => setup.value?.endpoint || location.origin + "/mcp");
const local = computed(() => {
  const { hostname } = new URL(endpoint.value);
  return hostname === "localhost" || hostname.endsWith(".localhost") || hostname === "[::1]" || /^127\.\d+\.\d+\.\d+$/.test(hostname);
});
const json = computed(() => setup.value ? JSON.stringify({
  mcpServers: { pulla: { type: "http", url: endpoint.value, headers: { Authorization: "Bearer " + setup.value.token } } },
}, null, 2) : "");

async function load() {
  error.value = "";
  try {
    const data = await request<{ token: string; prefix: string; endpoint: string | null }>(
      "/api/me/tokens/" + encodeURIComponent(props.id) + "/config", { method: "POST" },
    );
    setup.value = data;
    emit("prefix", data.prefix);
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("mcpAccess.errLoadConfig");
  }
}

async function copy() {
  if (!json.value) return;
  try {
    await navigator.clipboard.writeText(instructions.value + "\n\n" + json.value);
    feedback.value = t("mcpAccess.copied");
  } catch {
    const selection = window.getSelection();
    if (!selection || !copyBody.value) {
      feedback.value = t("mcpAccess.copyManual");
      return;
    }
    const range = document.createRange();
    range.selectNodeContents(copyBody.value);
    selection.removeAllRanges();
    selection.addRange(range);
    feedback.value = t("mcpAccess.copySelected");
    try {
      if (document.execCommand("copy")) {
        selection.removeAllRanges();
        feedback.value = t("mcpAccess.copied");
      }
    } catch {
      // Keep the selection available when the browser requires a manual copy.
    }
  }
}
onMounted(load);
</script>

<template>
  <section class="credential-config" :aria-label="t('mcpAccess.configSectionAria')">
    <template v-if="setup">
      <div ref="copyBody">
        <p class="instruction">{{ instructions }}</p>
        <pre class="config-code"><code>{{ json }}</code></pre>
      </div>
      <footer class="config-footer">
        <div class="copy-action">
          <button type="button" class="btn primary" @click="copy">{{ t("mcpAccess.copyConfig") }}</button>
          <span v-if="feedback" role="status" class="copy-feedback">{{ feedback }}</span>
        </div>
        <p v-if="local" class="config-note">{{ t("mcpAccess.localNote") }}</p>
      </footer>
    </template>
    <div v-else-if="error" class="config-error" role="alert">{{ error }} <button class="btn compact" @click="load">{{ t("mcpAccess.retry") }}</button></div>
    <p v-else class="config-note" role="status">{{ t("mcpAccess.loadingConfig") }}</p>
  </section>
</template>

<style scoped>
.credential-config { margin-top: 12px; padding: 16px; border: 1px solid var(--line); border-radius: 10px; background: var(--surface-soft); min-width: 0; }
.instruction { margin: 0 0 12px; color: var(--ink); font-size: 13px; line-height: 1.65; overflow-wrap: anywhere; }
.config-code { margin: 0; padding: 12px 14px; border: 1px solid var(--line); border-radius: 7px; background: var(--card, white); color: var(--ink); font: 12px/1.6 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; white-space: pre-wrap; overflow-wrap: anywhere; }
.config-code code { padding: 0; background: none; font: inherit; }
.config-footer { display: grid; gap: 9px; margin-top: 14px; }
.copy-action, .config-error { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.config-note, .copy-feedback { margin: 0; color: var(--muted); font-size: 12px; line-height: 1.5; }
.config-error { color: var(--danger); font-size: 13px; }
</style>
