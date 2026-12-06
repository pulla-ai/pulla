<script setup lang="ts">
// 会话内一键切换模型（强推理 / 快速 / 具体预设）。独立组件，页头只需挂一个标签。
import { computed, onMounted, ref, useId, watch } from "vue";
import { modelApi, type ChatSessionDetail, type ModelChoice, type ResolvedModel } from "../api";
import { t } from "../i18n";

const props = defineProps<{ sessionId: string; pendingChoice?: string; running?: boolean; detail?: (ChatSessionDetail & { model_preset?: string | null; model?: ResolvedModel }) | null }>();
const emit = defineEmits<{ changed: [detail: ChatSessionDetail]; selected: [id: string] }>();

const hintId = useId();
const runningHint = computed(() => t("chat.modelRunningHint"));
const choices = ref<ModelChoice[]>([]);
const busy = ref(false);
const defaultModel = ref<ResolvedModel | null>(null);
const error = ref("");
const current = computed(() => props.sessionId ? props.detail?.model_preset || "" : props.pendingChoice || "");
const resolved = computed(() => props.detail?.model);
const tiers = computed(() => choices.value.filter((c) => c.id.startsWith("@")));
const presets = computed(() => choices.value.filter((c) => !c.id.startsWith("@")));
const defaultOptionLabel = computed(() => t("chat.modelFollowDefault", { model: defaultModel.value?.model || t("chat.modelNotConfigured") }));
const groups = computed(() => {
  const groups = new Map<string, { id: string; label: string; models: ModelChoice[] }>();
  for (const model of presets.value) {
    const key = model.scope + ':' + (model.connection_id || model.scope);
    if (!groups.has(key)) groups.set(key, { id: key, label: `${model.scope === "personal" ? t("chat.scopePersonal") : t("chat.scopeEnterprise")} · ${model.connection_name || t("chat.modelFallback")}`, models: [] });
    groups.get(key)!.models.push(model);
  }
  return [...groups.values()];
});

async function loadChoices() {
  try {
    const result = await modelApi.choices();
    choices.value = result.choices;
    defaultModel.value = result.resolved;
  } catch {
    choices.value = [];
  }
}

async function pick(id: string) {
  if (busy.value || props.running) return;
  if (!props.sessionId) { emit("selected", id); return; }
  const next = id;
  if (next === current.value) return;
  busy.value = true;
  error.value = "";
  try {
    emit("changed", await modelApi.setSessionModel(props.sessionId, next));
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("chat.modelSwitchFailed");
  } finally {
    busy.value = false;
  }
}

onMounted(loadChoices);
watch(() => props.sessionId, loadChoices);
</script>

<template>
  <div v-if="choices.length || defaultModel?.configured" class="model-switcher" :title="running ? runningHint : resolved ? t('chat.modelCurrentTitle', { model: resolved.model }) + (resolved.fallback ? t('chat.modelFallbackSuffix', { fallback: resolved.fallback }) : '') : ''">
    <select
      class="ms-select"
      :aria-label="t('chat.modelSwitchAria')"
      :aria-describedby="running ? hintId : undefined"
      @focus="loadChoices"
      :value="current"
      :disabled="busy || running"
      @change="pick(($event.target as HTMLSelectElement).value)"
    >
      <option value="">{{ defaultOptionLabel }}</option>
      <optgroup v-if="tiers.length" :label="t('chat.modelQuickTiers')">
        <option v-for="tier in tiers" :key="tier.id" :value="tier.id">{{ tier.label }} · {{ tier.model }}</option>
      </optgroup>
      <optgroup v-for="group in groups" :key="group.id" :label="group.label">
        <option v-for="item in group.models" :key="item.id" :value="item.id">{{ group.label }} / {{ item.label }}{{ item.label !== item.model ? ' · ' + item.model : '' }}</option>
      </optgroup>
    </select>
    <small v-if="running" :id="hintId" class="running-hint">{{ runningHint }}</small>
    <span v-if="error" class="error">{{ error }}</span>
  </div>
</template>

<style scoped>
.model-switcher {
  display: inline-flex;
  flex-direction: column;
  align-items: stretch;
  gap: 4px;
  min-width: 72px;
  max-width: 240px;
  flex: 0 1 240px;
}
.running-hint { font-size: 11px; line-height: 1.4; color: var(--muted); }
.ms-select {
  height: 32px;
  font-size: 12px;
  line-height: 1.2;
  padding: 0 24px 0 9px;
  border: 1px solid #e7e0d2;
  border-radius: 8px;
  background-color: #f7f3eb;
  color: var(--ink);
  width: 100%;
  max-width: 240px;
  min-width: 0;
  text-overflow: ellipsis;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}
.ms-select:hover {
  background-color: #f1ebe0;
  border-color: #d6ccba;
}
</style>
