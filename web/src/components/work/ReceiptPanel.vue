<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { missingFiles, describeFiles } from "../../utils/fileContract";
import type { Lamp, OriginalReceipt, ReceiptSelection } from "../../workApi";
import { formatTime } from "../../api";
import { t } from "../../i18n";
import ArtifactPreview from "./ArtifactPreview.vue";

const props = defineProps<{
  step: Lamp;
  root?: string;
  revision?: number;
  editable?: boolean;
  rehearsal?: boolean;
  busy?: boolean;
  attachments?: File[];
  modifiedWarning?: boolean;
}>();
const emit = defineEmits<{ adopt: [selection: ReceiptSelection]; change: [] }>();
const checked = ref<string[]>([]);
const confirmed = ref(false);
const note = ref("");
function isHttpError(r: OriginalReceipt): r is OriginalReceipt & { http_status: number } {
  return r.http_status != null && (r.http_status < 200 || r.http_status >= 300);
}
function isProtocolError(r: OriginalReceipt) {
  return isHttpError(r) || r.protocol_error;
}
const pending = computed(() => (props.step.receipts || []).filter(r => !r.adopted));
const adoptedStatuses = computed(() => [...new Set((props.step.receipts || []).flatMap(r =>
  r.adopted && r.kind === "action" && isHttpError(r)
    ? [r.http_status] : []))]);
const chosen = computed(() => pending.value.filter(r => checked.value.includes(r.receipt_id)));
const replaced = computed(() => chosen.value.some(r => r.newer_receipt_id));
const stale = computed(() => replaced.value || chosen.value.some(r => r.stale_upstream));
watch(() => pending.value.map(r => [r.receipt_id, r.stale_upstream, r.newer_receipt_id]).join("|"), () => {
  const [only] = pending.value;
  checked.value = pending.value.length === 1 && only.kind === "capture" && !only.stale_upstream && !only.newer_receipt_id && !only.truncated
    && !isProtocolError(only) ? [only.receipt_id] : [];
}, { immediate: true });
watch(checked, () => { confirmed.value = false; note.value = ""; emit("change"); });
const missing = computed(() => missingFiles(props.step.expected_files, [
  ...(props.step.files || []).map(f => ({ ...f, name: f.filename })),
  ...chosen.value.flatMap(r => r.files.map(f => ({ ...f, name: f.filename }))),
  ...(props.attachments || []),
]));
const simulate = computed(() => props.rehearsal && chosen.value.length > 0 && missing.value.length > 0);
function submit() {
  emit("adopt", {
    ...(simulate.value ? { simulate_supplements: true } : {}),
    ...(chosen.value.length ? { receipt_ids: chosen.value.map(r => r.receipt_id) } : {}),
    ...(stale.value ? { confirm_stale_receipt: confirmed.value, stale_receipt_note: note.value.trim() } : {}),
  });
}
const modified = computed(() => props.step.provenance === "modified_receipt" || props.step.receipt_modified);
</script>

<template>
  <section v-if="step.receipts?.length" class="receipts" @click.stop>
    <div v-if="modified" class="modified">
      <strong>{{ t("work.receipts.modified") }}</strong>
      <div v-if="step.modification_note">{{ step.modification_note }}</div>
    </div>
    <div v-if="step.stale_receipt_adopted" class="historical">
      <strong>{{ t("work.receipts.reused") }}</strong> · {{ step.stale_receipt_ids?.join("、") }}
      <div v-if="step.stale_receipt_note">{{ step.stale_receipt_note }}</div>
    </div>
    <details :open="editable">
      <summary>{{ t(editable ? "work.receipts.title" : "work.receipts.originals") }} · {{ step.receipts.length }}
        <span v-for="status in adoptedStatuses" :key="status" class="http-warning"> · HTTP {{ status }}</span>
      </summary>
      <div v-for="r in step.receipts" :key="r.receipt_id" class="entry">
        <label>
          <input v-if="editable && !r.adopted" v-model="checked"
            type="checkbox" :value="r.receipt_id" :disabled="busy" />
          <strong class="receipt-title" :title="r.capability_title || r.handler">{{ r.capability_title || r.handler }}</strong>
          <span v-if="r.connector_tool">{{ r.connector_tool }}</span>
          <span v-if="r.http_status != null" :class="{ 'http-warning': isHttpError(r) }">HTTP {{ r.http_status }}</span>
          <span v-if="r.protocol_error" class="http-warning">{{ t("work.receipts.mcpError") }}</span>
          <span v-if="r.adopted" class="accepted">{{ t("work.receipts.accepted") }}</span>
          <span v-if="r.provenance === 'manual_verified'">{{ t("work.track.provenanceManual") }}</span>
        </label>
        <div v-if="r.newer_receipt_id" class="historical">
          {{ t(r.body_changed ? "work.receipts.newValue" : "work.receipts.newRead", { id: r.newer_receipt_id }) }}
        </div>
        <div v-if="r.stale_upstream" class="historical">{{ t("work.receipts.stale", { revision: r.baseline_revision ?? '' }) }}</div>
        <details :open="isProtocolError(r)">
          <summary>{{ r.recorded_at && formatTime(r.recorded_at, undefined, true) }} · {{ r.receipt_id }}</summary>
          <div v-if="r.request_id">request_id · {{ r.request_id }}</div>
          <div v-if="r.related_request_id">related_request_id · {{ r.related_request_id }}</div>
          <strong v-if="r.truncated">{{ t("work.receipts.partial", { bytes: r.stored_bytes ?? 0 }) }}</strong>
          <small v-if="r.raw_encoding">{{ r.raw_encoding }}</small>
          <pre>{{ typeof r.raw_body === "string" ? r.raw_body || t("work.receipts.empty") : JSON.stringify(r.raw_body, null, 2) }}</pre>
          <template v-if="root">
            <ArtifactPreview v-for="f in r.files" :key="f.sha256 + f.filename" :root="root" :file="f" :revision="revision" />
          </template>
        </details>
      </div>
      <template v-if="editable && (pending.length || step.step_open)">
        <small v-if="(attachments || rehearsal) && missing.length" class="need">{{ t("work.track.needFiles", {
          files: describeFiles(missing, t("work.filesOr"), t("work.listSep"), t("work.anyFileLabel")),
        }) }}</small>
        <slot />
        <div v-if="stale" class="historical">
          <label><input v-model="confirmed" type="checkbox" :disabled="busy" />{{ t("work.receipts.confirmStale") }}</label>
          <input v-if="confirmed" v-model="note" :placeholder="t(replaced ? 'work.receipts.reason' : 'work.receipts.staleNote')" :aria-label="t(replaced ? 'work.receipts.reason' : 'work.receipts.staleNote')" :disabled="busy" />
        </div>
        <button type="button" class="btn sm delivery-submit" :class="modifiedWarning ? 'warm' : 'primary'"
          :disabled="busy || (!chosen.length && !attachments?.length && !step.step_open) || (stale && !confirmed)"
          @click="submit">{{ t(simulate ? "work.receipts.simulate" : modifiedWarning ? "work.receipts.override" : attachments?.length
            ? (chosen.length || step.step_open ? "work.receipts.supplement" : "work.track.submitDelivery")
            : "work.receipts.adopt") }}</button>
      </template>
    </details>
  </section>
</template>

<style scoped>
.http-warning { color: var(--danger, #b42318); font-weight: 700; }
.receipts { width: 100%; min-width: 0; text-align: left; font-size: 12px; line-height: 1.6; overflow-wrap: anywhere; }
.receipts > details { background: var(--surface-soft, #faf7f2); border: 1px solid #ece5d8; border-radius: 8px; padding: 8px 12px; }
summary { cursor: pointer; font-weight: 600; }
.entry { border-block-start: 1px solid var(--line, #dfd8ca); margin-top: 8px; padding-block: 8px 3px; }
.entry label { display: flex; gap: 6px; align-items: center; flex-wrap: nowrap; min-width: 0; }
.entry .receipt-title { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; }
.historical { background: #c7881512; border-inline-start: 3px solid #c78815; padding: 6px 9px; margin: 6px 0; }
.historical label, .need { display: block; margin-block: 6px; }
.historical input:not([type=checkbox]) { width: 100%; }
.entry input, .historical input[type=checkbox] { width: auto; accent-color: currentColor; }
.entry summary { color: var(--muted); font-weight: normal; }
.accepted { color: var(--ok, #207448); }
.modified { color: var(--danger, #993813); padding: 6px 9px; margin-bottom: 6px; border-inline-start: 3px solid; background: #cf621015; }
pre { max-height: 225px; overflow: auto; padding: 8px; background: #968a7514; white-space: pre-wrap; word-break: break-all; user-select: text; }
.btn { margin-top: 6px; max-width: 100%; white-space: normal; }
</style>
