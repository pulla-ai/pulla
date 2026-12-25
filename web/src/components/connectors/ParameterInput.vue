<script setup lang="ts">
import { ref } from "vue";
import type { Parameter } from "../../connectors";
import { t } from "../../i18n";
const props = defineProps<{ field: Parameter; modelValue?: any }>();
const emit = defineEmits<{ "update:modelValue": [value: any] }>();
const error = ref("");
const text = () => typeof props.modelValue === "object" && props.modelValue != null ? JSON.stringify(props.modelValue, null, 2) : props.modelValue ?? "";
function updateBoolean(event: Event) {
  const value = (event.currentTarget as HTMLSelectElement).value;
  emit("update:modelValue", value === "" ? undefined : value === "true");
}
function updateNumber(event: Event) {
  const input = event.currentTarget as HTMLInputElement;
  emit("update:modelValue", input.value === "" ? undefined : input.valueAsNumber);
}
function updateText(event: Event) {
  const input = event.currentTarget as HTMLInputElement | HTMLTextAreaElement;
  emit("update:modelValue", input.value || undefined);
}
async function fileChanged(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0];
  error.value = "";
  if (!file) { emit("update:modelValue", undefined); return; }
  if (file.size > 2 * 1024 * 1024) { error.value = t("connector.errFileTooLarge"); emit("update:modelValue", undefined); return; }
  const reader = new FileReader();
  reader.onload = () => emit("update:modelValue", { filename: file.name, encoding: "base64", content: String(reader.result).split(",")[1] });
  reader.onerror = () => { error.value = t("connector.errFileRead"); };
  reader.readAsDataURL(file);
}
</script>
<template>
  <select v-if="field.type === 'boolean'" :aria-label="field.label" :value="modelValue == null ? '' : String(modelValue)"
    @change="updateBoolean">
    <option value="">{{ t("connector.notSet") }}</option><option value="true">{{ t("connector.boolTrue") }}</option><option value="false">{{ t("connector.boolFalse") }}</option>
  </select>
  <select v-else-if="field.options?.length" :aria-label="field.label" :value="modelValue ?? ''" @change="updateText">
    <option value="">{{ t("connector.notSet") }}</option>
    <option v-for="opt in field.options" :key="opt" :value="opt">{{ opt }}</option>
  </select>
  <textarea v-else-if="field.type === 'json'" rows="3" :aria-label="field.label" :value="text()" :placeholder="t('connector.jsonPlaceholder')"
    @input="updateText" @compositionend="updateText" @change="updateText" />
  <template v-else-if="field.type === 'file'">
    <span class="btn file-choice">{{ t("connector.chooseFile") }}<input type="file" :aria-label="field.label" @change="fileChanged" /></span><small v-if="modelValue?.filename">{{ modelValue.filename }}</small>
    <small v-if="error" class="error">{{ error }}</small>
  </template>
  <div v-else-if="field.type === 'number' || field.type === 'integer'" class="param-num-wrap">
    <!-- Let the panel scroll without stepping the focused amount or version. -->
    <input type="number" :step="field.type === 'integer' ? 1 : 'any'"
      :aria-label="field.label" :value="modelValue ?? ''" @input="updateNumber"
      @wheel.passive="($event.currentTarget as HTMLInputElement).blur()" />
    <span v-if="field.unit" class="param-unit">{{ field.unit }}</span>
  </div>
  <input v-else type="text" :aria-label="field.label" :value="modelValue ?? ''" @input="updateText" @compositionend="updateText" @change="updateText" />
</template>
<style scoped>
.param-num-wrap { display: flex; align-items: center; gap: 6px; width: 100%; }
.param-num-wrap input { flex: 1 1 auto; min-width: 0; }
.param-unit { font-size: 12px; color: var(--muted, #6e685f); white-space: nowrap; }
</style>
