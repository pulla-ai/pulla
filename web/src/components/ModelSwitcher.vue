<script setup lang="ts">
// 会话内一键切换模型（强推理 / 快速 / 具体预设）。独立组件，页头只需挂一个标签。
import { computed, onMounted, ref, watch } from "vue";
import { modelApi, type ChatSessionDetail, type ModelChoice, type ResolvedModel } from "../api";
import { t } from "../i18n";

const props = defineProps<{ sessionId: string; pendingChoice?: string; running?: boolean; detail?: (ChatSessionDetail & { model_preset?: string | null; model?: ResolvedModel }) | null }>();
const emit = defineEmits<{ changed: [detail: ChatSessionDetail]; selected: [id: string] }>();

const choices = ref<ModelChoice[]>([]);
const busy = ref(false);
const defaultModel = ref<ResolvedModel | null>(null);
const error = ref("");
const current = computed(() => props.sessionId ? props.detail?.model_preset || "" : props.pendingChoice || "");
const resolved = computed(() => props.detail?.model);
const tiers = computed(() => choices.value.filter((c) => c.id.startsWith("@")));
const presets = computed(() => choices.value.filter((c) => !c.id.startsWith("@")));
const defaultOptionLabel = computed(() => t("chat.modelDefaultShort"));
const switcherTitle = computed(() => {
  const active = resolved.value || defaultModel.value;
  if (!active?.model) return t("chat.modelSwitchAria");
  return t("chat.modelCurrentTitle", { model: active.model }) + (active.fallback ? t("chat.modelFallbackSuffix", { fallback: active.fallback }) : "");
});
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
  const sid = props.sessionId;
  const selected = props.pendingChoice;
  try {
    const result = await modelApi.choices();
    if (sid !== props.sessionId) return;
    choices.value = result.choices;
    defaultModel.value = result.resolved;
    if (!sid && selected && selected === props.pendingChoice && !choices.value.some(c => c.id === selected)) {
      emit("selected", "");
    }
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
  <div v-if="choices.length || defaultModel?.configured" class="model-switcher" :title="switcherTitle">
    <select
      class="ms-select"
      :aria-label="t('chat.modelSwitchAria')"
      @focus="loadChoices"
      :value="current"
      :disabled="busy || running"
      @change="pick(($event.target as HTMLSelectElement).value)"
    >
      <option value="">{{ defaultOptionLabel }}</option>
      <optgroup v-if="tiers.length" :label="t('chat.modelQuickTiers')">
        <option v-for="tier in tiers" :key="tier.id" :value="tier.id">{{ tier.label }}</option>
      </optgroup>
      <optgroup v-for="group in groups" :key="group.id" :label="group.label">
        <option v-for="item in group.models" :key="item.id" :value="item.id">{{ item.label }}</option>
      </optgroup>
    </select>
    <span v-if="error" class="error">{{ error }}</span>
  </div>
</template>

<style scoped>
.model-switcher {
  display: inline-flex;
  flex-direction: column;
  align-items: stretch;
  gap: 4px;
  min-width: 78px;
  max-width: 176px;
  flex: 0 1 auto;
}
.ms-select {
  height: 30px;
  font-size: 12.5px;
  line-height: 1;
  padding: 0 22px 0 8px;
  border: 1px solid transparent;
  border-radius: 6px;
  background-color: transparent;
  color: var(--muted, #645d53);
  width: auto;
  max-width: 176px;
  min-width: 0;
  text-overflow: ellipsis;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}
.ms-select:hover,
.ms-select:focus {
  background-color: #f3eee5;
  border-color: transparent;
  color: var(--ink);
}
</style>
