<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from "vue";
import { formatTime, request } from "../../api";
import { t } from "../../i18n";
import { attachSubOrder, listAttachableSubOrders, orderPath, sharePath, type LedgerRow, type Order } from "../../workApi";
import ArtifactPreview from "./ArtifactPreview.vue";
import OutcomeNotes from "./OutcomeNotes.vue";

const props = defineProps<{ order: Order; step: string; sid?: string }>();
const emit = defineEmits<{ close: []; attached: [value: Order] }>();
const dialog = ref<HTMLDialogElement>();
const q = ref(""), offset = ref(0), total = ref(0);
const rows = ref<LedgerRow[]>([]), selected = ref<Order>();
const busy = ref(false), loading = ref(false), error = ref("");
let serial = 0, previewSerial = 0, timer: ReturnType<typeof setTimeout>;
async function load() {
  const seq = ++serial;
  loading.value = true; error.value = ""; selected.value = undefined; ++previewSerial;
  try {
    const result = await listAttachableSubOrders(props.order, props.step, q.value, offset.value);
    if (seq !== serial) return;
    rows.value = result.items; total.value = result.total;
  } catch (e) { if (seq === serial) error.value = String(e instanceof Error ? e.message : e); }
  finally { if (seq === serial) loading.value = false; }
}
async function preview(row: LedgerRow) {
  const seq = ++previewSerial;
  error.value = "";
  try {
    const result = await request<Order>(sharePath(row.kind, row.order_id) + (row.revision ? `?revision=${row.revision}` : ""));
    if (seq === previewSerial) selected.value = result;
  } catch (e) { if (seq === previewSerial) error.value = e instanceof Error ? e.message : String(e); }
}
async function attach(row: LedgerRow) {
  if (busy.value) return;
  busy.value = true; error.value = "";
  try { emit("attached", await attachSubOrder(props.order, props.step, row, props.sid)); }
  catch (e) { error.value = e instanceof Error ? e.message : String(e); }
  finally { busy.value = false; }
}
watch(q, () => { clearTimeout(timer); offset.value = 0; timer = setTimeout(load, 250); });
onMounted(() => { dialog.value?.showModal(); void load(); });
onUnmounted(() => { clearTimeout(timer); ++serial; ++previewSerial; });
</script>

<template>
  <dialog ref="dialog" class="sub-attach-dialog" aria-labelledby="sub-attach-title" @cancel.prevent="!busy && emit('close')">
    <header><h3 id="sub-attach-title">{{ t('work.sub.attach') }}</h3><button class="btn ghost compact" :disabled="busy" :aria-label="t('work.sub.close')" @click="emit('close')">×</button></header>
    <p class="muted">{{ t('work.sub.attachHint') }}</p>
    <input v-model="q" type="search" :disabled="busy" :placeholder="t('work.sub.search')" :aria-label="t('work.sub.search')" />
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="loading" role="status">{{ t('work.sub.loading') }}</p>
    <p v-else-if="!rows.length" class="muted">{{ t('work.sub.empty') }}</p>
    <div v-else class="sub-candidates">
      <article v-for="row in rows" :key="row.order_id">
        <strong>{{ row.subject || row.intent }}</strong>
        <small class="muted">{{ row.owner }} · {{ formatTime(row.updated) }} · r{{ row.revision }}</small>
        <OutcomeNotes :outcome="row.outcome" />
        <div class="sub-actions"><button class="btn ghost compact" :disabled="busy" @click="preview(row)">{{ t('work.sub.files') }}</button><button class="btn soft compact" :disabled="busy" @click="attach(row)">{{ t('work.sub.attachConfirm') }}</button></div>
        <div v-if="selected?.order_id === row.order_id" class="sub-originals">
          <template v-for="step in selected.steps" :key="step.id"><ArtifactPreview v-for="f in step.files" :key="step.id + f.sha256 + f.filename" :root="orderPath(selected.kind, selected.order_id)" :file="f" :revision="selected.revision" /></template>
        </div>
      </article>
    </div>
    <footer><span class="muted">{{ t('work.sub.page', { total }) }}</span><button class="btn ghost compact" :disabled="loading || busy || offset === 0" @click="offset -= 10; load()">{{ t('work.sub.previous') }}</button><button class="btn ghost compact" :disabled="loading || busy || offset + 10 >= total" @click="offset += 10; load()">{{ t('work.sub.next') }}</button></footer>
  </dialog>
</template>

<style scoped>
.sub-attach-dialog { width: min(680px, calc(100vw - 32px)); max-height: 85dvh; padding: 24px; border: 1px solid var(--line); border-radius: 20px; background: var(--card); color: var(--ink); overflow: auto; }
.sub-attach-dialog::backdrop { background: #17151066; }
header, footer, .sub-actions { display: flex; align-items: center; gap: 10px; }
header { justify-content: space-between; } h3 { margin: 0; }
input { width: 100%; min-height: 40px; padding: 8px 12px; } .sub-candidates { margin-top: 16px; }
article { padding: 16px 0; border-bottom: 1px solid var(--line); overflow-wrap: anywhere; }
article strong, article small { display: block; margin-bottom: 8px; } .sub-actions { justify-content: flex-end; flex-wrap: wrap; }
.sub-originals { margin-top: 12px; } footer { justify-content: flex-end; margin-top: 16px; flex-wrap: wrap; } footer span { margin-right: auto; }
</style>
