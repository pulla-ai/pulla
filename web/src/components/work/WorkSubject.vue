<script setup lang="ts">
import { nextTick, ref } from "vue";
import { request } from "../../api";
import { t } from "../../i18n";
import { orderPath, type Order } from "../../workApi";
import NavIcon from "../NavIcon.vue";

const props = defineProps<{ order: Order; editable?: boolean; compact?: boolean }>();
const emit = defineEmits<{ renamed: [order: Order] }>();
const editing = ref(false);
const value = ref("");
const busy = ref(false);
const error = ref("");
const input = ref<HTMLInputElement>();
async function edit() {
  value.value = props.order.subject || props.order.intent;
  error.value = "";
  editing.value = true;
  await nextTick();
  input.value?.select();
}
async function save() {
  if (busy.value || !value.value.trim()) return;
  busy.value = true;
  error.value = "";
  try {
    const order = await request<Order>(orderPath(props.order.kind, props.order.order_id), {
      method: "PATCH", body: JSON.stringify({ subject: value.value.trim(), revision: props.order.revision }),
    });
    emit("renamed", order);
    editing.value = false;
  } catch (e) { error.value = e instanceof Error ? e.message : t("work.subject.saveFailed"); }
  finally { busy.value = false; }
}
</script>

<template>
  <div class="work-subject" :class="{ compact }">
    <form v-if="editing" class="subject-edit" @submit.prevent="save">
      <input ref="input" v-model="value" :aria-label="t('work.subject.inputAria')" maxlength="200" :disabled="busy" @keydown.esc.stop="editing = false" />
      <button class="btn soft compact" :disabled="busy || !value.trim()">{{ busy ? t("work.saving") : t("work.save") }}</button>
      <button class="btn ghost compact" type="button" :disabled="busy" @click="editing = false">{{ t("work.cancel") }}</button>
    </form>
    <div v-else class="subject-line">
      <h3 :title="order.subject || order.intent">{{ order.subject || order.intent }}</h3>
      <button
        v-if="editable"
        class="btn ghost icon-btn subject-edit-btn"
        type="button"
        :title="t('work.subject.edit')"
        :aria-label="t('work.subject.editAria')"
        @click="edit"
      >
        <NavIcon name="edit" :size="14" />
      </button>
    </div>
    <p v-if="!compact && order.subject && order.subject !== order.intent" class="subject-intent">{{ t("work.subject.openingIntent", { intent: order.intent }) }}</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
  </div>
</template>

<style scoped>
.work-subject { min-width: 0; width: 100%; }
.subject-line, .subject-edit { display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; }
.subject-line h3 { margin: 0; font-size: 16px; font-weight: 600; line-height: 1.4; overflow-wrap: anywhere; text-wrap: balance; flex: 1 1 auto; min-width: 0; }
.subject-edit-btn {
  flex-shrink: 0;
  width: 26px;
  height: 26px;
  padding: 0;
  border-radius: 6px;
  color: var(--muted);
  opacity: 0.72;
  transition: opacity 140ms ease, color 140ms ease, background-color 140ms ease;
}
.work-subject:hover .subject-edit-btn,
.subject-edit-btn:focus-visible {
  opacity: 1;
  color: var(--ink);
}
.subject-edit input { flex: 1; min-width: 140px; }
.subject-intent { margin: 4px 0 0; font-size: 12px; color: var(--muted); overflow-wrap: anywhere; text-wrap: pretty; }
.compact .subject-line { flex-wrap: nowrap; align-items: flex-start; }
.compact h3 { font-size: 14.5px; line-height: 1.4; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.compact .subject-edit { gap: 4px; }
</style>
