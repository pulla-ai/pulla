<script setup lang="ts">
import { ref } from "vue";
import { formatTime, request } from "../../api";
import { t } from "../../i18n";
import { ledgerDialoguePath, type Order } from "../../workApi";

const props = defineProps<{ order: Order }>();
type Page = {
  items: { seq: number; role: string; created_at: string; text: string; text_offset?: number }[];
  previous_offset: number | null;
  next_offset: number | null;
};
const page = ref<Page>();
const loading = ref(false);
const error = ref("");
async function load(offset = 0) {
  if (loading.value) return;
  loading.value = true;
  error.value = "";
  try {
    const { kind, order_id } = props.order;
    page.value = await request<Page>(ledgerDialoguePath(kind, order_id) + "?view=updates&offset=" + offset);
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <details v-if="order.post_archive_updates" class="followups" @toggle="($event.target as HTMLDetailsElement).open && !page && load()">
    <summary>{{ t("ledger.followups", { count: order.post_archive_updates.message_count, time: formatTime(order.post_archive_updates.latest_at) }) }}</summary>
    <p v-if="loading" role="status">{{ t("ledger.loadingDialogue") }}</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div v-if="page" class="entries">
      <article v-for="msg in page.items" :key="msg.seq + '-' + (msg.text_offset || 0)">
        <small>{{ t(msg.role === 'user' ? "ledger.dialogueUser" : "ledger.dialogueAssistant") }} · {{ formatTime(msg.created_at) }}</small>
        <p>{{ msg.text }}</p>
      </article>
      <button v-if="page.previous_offset != null" class="btn ghost compact" type="button" :disabled="loading" @click="load(page.previous_offset)">{{ t("ledger.prevPage") }}</button>
      <button v-if="page.next_offset != null" class="btn ghost compact" type="button" :disabled="loading" @click="load(page.next_offset)">{{ t("ledger.nextPage") }}</button>
    </div>
  </details>
</template>

<style scoped>
.followups { flex: none; padding: 10px 16px; font-size: 13px; background: var(--surface); border-bottom: 1px solid var(--line); }
summary { cursor: pointer; font-weight: 600; }
.entries { max-height: 35vh; overflow-y: auto; padding-top: 10px; }
small { color: var(--muted); }
article p { margin: 3px 0 12px; white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
