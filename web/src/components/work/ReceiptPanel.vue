<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { missingFiles, describeFiles } from "../../utils/fileContract";
import { isHistoricalReceipt } from "../../utils/workStepDisplay";
import type { Lamp, OriginalReceipt, ReceiptSelection } from "../../workApi";
import { formatTime, formatTimeWithZone } from "../../api";
import { t } from "../../i18n";
import ArtifactPreview from "./ArtifactPreview.vue";

const props = defineProps<{
  step: Lamp;
  root?: string;
  revision?: number;
  editable?: boolean;
  embedded?: boolean;
  rehearsal?: boolean;
  busy?: boolean;
  assistantRunning?: boolean;
  attachments?: File[];
  modifiedWarning?: boolean;
}>();
const emit = defineEmits<{ adopt: [selection: ReceiptSelection]; change: [] }>();
const controlsLocked = computed(() => Boolean(props.busy || props.assistantRunning));
const checked = ref<string[]>([]);
const confirmed = ref(false);
const note = ref("");
function isHttpError(r: OriginalReceipt): r is OriginalReceipt & { http_status: number } {
  return r.http_status != null && (r.http_status < 200 || r.http_status >= 300);
}
function isProtocolError(r: OriginalReceipt) {
  return isHttpError(r) || r.protocol_error;
}
function humanCapTitle(r: OriginalReceipt): string {
  const cap = (r.capability_title || "").trim();
  if (cap && cap !== r.handler && !cap.startsWith("starters.")) return cap;
  return props.step.label || cap || r.handler;
}
const hasAdoptedReceipt = computed(() => (props.step.receipts || []).some((r) => r.adopted));
function isSupersededReceipt(r: OriginalReceipt): boolean {
  if (r.adopted) return false;
  if (isHistoricalReceipt(r)) return true;
  // Once a step is completed with an adopted receipt (e.g. initial 503 later reconciled to 200),
  // keep older unadopted receipts cleanly folded under the historical group.
  if (hasAdoptedReceipt.value && (props.step.state === "done" || !props.editable)) return true;
  return false;
}
const sortedReceipts = computed(() => {
  const list = [...(props.step.receipts || [])];
  list.sort((a, b) => {
    const rank = (r: OriginalReceipt) => (r.adopted ? 0 : isSupersededReceipt(r) ? 2 : 1);
    return rank(a) - rank(b);
  });
  return list;
});
const primaryReceipts = computed(() => sortedReceipts.value.filter(r => r.adopted || !isSupersededReceipt(r)));
const olderReceipts = computed(() => sortedReceipts.value.filter(r => isSupersededReceipt(r)));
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
    <component
      :is="embedded ? 'div' : 'details'"
      :open="embedded ? undefined : editable"
      :class="{ 'receipts-embedded': embedded }"
    >
      <summary v-if="!embedded">{{ t(editable ? "work.receipts.title" : "work.receipts.originals") }} · {{ step.receipts.length }}
        <span v-for="status in adoptedStatuses" :key="status" class="http-warning"> · HTTP {{ status }}</span>
      </summary>
      <div
        v-for="r in (primaryReceipts.length ? primaryReceipts : olderReceipts)"
        :key="r.receipt_id"
        class="entry"
        :class="{ 'entry-adopted': r.adopted, 'entry-selectable': editable && !r.adopted }"
      >
        <label>
          <input v-if="editable && !r.adopted" v-model="checked"
            type="checkbox" :value="r.receipt_id" :disabled="controlsLocked" />
          <strong class="receipt-title" :title="humanCapTitle(r)">{{ humanCapTitle(r) }}</strong>
          <span v-if="isHttpError(r)" class="http-warning">HTTP {{ r.http_status }}</span>
          <span v-if="r.protocol_error" class="http-warning">{{ t("work.receipts.mcpError") }}</span>
          <span v-if="r.adopted" class="status-pill accepted">{{ t("work.receipts.accepted") }}</span>
          <span v-else-if="isSupersededReceipt(r)" class="status-pill old">{{ t("work.receipts.statusHistorical") }}</span>
          <span v-else class="status-pill pending">{{ t("work.receipts.statusPending") }}</span>
          <span v-if="r.provenance === 'manual_verified'" class="muted">{{ t("work.track.provenanceManual") }}</span>
        </label>
        <div v-if="r.newer_receipt_id" class="historical">
          {{ t(r.body_changed ? "work.receipts.newValue" : "work.receipts.newRead", { id: r.newer_receipt_id }) }}
        </div>
        <div v-if="r.stale_upstream" class="historical">{{ t("work.receipts.stale", { revision: r.baseline_revision ?? '' }) }}</div>
        <details :open="isProtocolError(r)">
          <summary :title="r.recorded_at ? formatTimeWithZone(r.recorded_at) : undefined">
            <template v-if="r.recorded_at">{{ formatTime(r.recorded_at, undefined, true) }} · </template>{{ t("work.receipts.techDetails") }}
          </summary>
          <div class="tech-meta">
            <div>receipt_id · {{ r.receipt_id }}</div>
            <div v-if="r.handler">handler · {{ r.handler }}</div>
            <div v-if="r.connector_tool">tool · {{ r.connector_tool }}</div>
            <div v-if="r.http_status != null && !isHttpError(r)">HTTP {{ r.http_status }}</div>
            <div v-if="r.request_id">request_id · {{ r.request_id }}</div>
            <div v-if="r.related_request_id">related_request_id · {{ r.related_request_id }}</div>
          </div>
          <strong v-if="r.truncated">{{ t("work.receipts.partial", { bytes: r.stored_bytes ?? 0 }) }}</strong>
          <small v-if="r.raw_encoding">{{ r.raw_encoding }}</small>
          <pre>{{ typeof r.raw_body === "string" ? r.raw_body || t("work.receipts.empty") : JSON.stringify(r.raw_body, null, 2) }}</pre>
          <template v-if="root">
            <ArtifactPreview v-for="f in r.files" :key="f.sha256 + f.filename" :root="root" :file="f" :revision="revision" />
          </template>
        </details>
      </div>
      <details v-if="primaryReceipts.length && olderReceipts.length" class="older-group">
        <summary>{{ t("work.receipts.olderGroup", { count: olderReceipts.length }) }}</summary>
        <div
          v-for="r in olderReceipts"
          :key="r.receipt_id"
          class="entry entry-old"
          :class="{ 'entry-selectable': editable && !r.adopted }"
        >
          <label>
            <input v-if="editable && !r.adopted" v-model="checked"
              type="checkbox" :value="r.receipt_id" :disabled="controlsLocked" />
            <strong class="receipt-title" :title="humanCapTitle(r)">{{ humanCapTitle(r) }}</strong>
            <span v-if="isHttpError(r)" class="http-warning">HTTP {{ r.http_status }}</span>
            <span v-if="r.protocol_error" class="http-warning">{{ t("work.receipts.mcpError") }}</span>
            <span class="status-pill old">{{ t("work.receipts.statusHistorical") }}</span>
          </label>
          <div v-if="r.newer_receipt_id" class="historical">
            {{ t(r.body_changed ? "work.receipts.newValue" : "work.receipts.newRead", { id: r.newer_receipt_id }) }}
          </div>
          <div v-if="r.stale_upstream" class="historical">{{ t("work.receipts.stale", { revision: r.baseline_revision ?? '' }) }}</div>
          <details :open="false">
            <summary :title="r.recorded_at ? formatTimeWithZone(r.recorded_at) : undefined">
              <template v-if="r.recorded_at">{{ formatTime(r.recorded_at, undefined, true) }} · </template>{{ t("work.receipts.techDetails") }}
            </summary>
            <div class="tech-meta">
              <div>receipt_id · {{ r.receipt_id }}</div>
              <div v-if="r.handler">handler · {{ r.handler }}</div>
              <div v-if="r.connector_tool">tool · {{ r.connector_tool }}</div>
              <div v-if="r.http_status != null && !isHttpError(r)">HTTP {{ r.http_status }}</div>
              <div v-if="r.request_id">request_id · {{ r.request_id }}</div>
              <div v-if="r.related_request_id">related_request_id · {{ r.related_request_id }}</div>
            </div>
            <strong v-if="r.truncated">{{ t("work.receipts.partial", { bytes: r.stored_bytes ?? 0 }) }}</strong>
            <small v-if="r.raw_encoding">{{ r.raw_encoding }}</small>
            <pre>{{ typeof r.raw_body === "string" ? r.raw_body || t("work.receipts.empty") : JSON.stringify(r.raw_body, null, 2) }}</pre>
            <template v-if="root">
              <ArtifactPreview v-for="f in r.files" :key="f.sha256 + f.filename" :root="root" :file="f" :revision="revision" />
            </template>
          </details>
        </div>
      </details>
      <template v-if="editable && (pending.length || step.step_open)">
        <small v-if="assistantRunning" class="assistant-review-hint" role="status">
          {{ t("work.receipts.assistantReviewingHint") }}
        </small>
        <small v-else-if="!busy && pending.length && !chosen.length && !attachments?.length" class="select-hint">
          {{ t("work.receipts.selectToAdoptHint") }}
        </small>
        <small v-else-if="!controlsLocked && (chosen.length || attachments?.length || rehearsal) && missing.length" class="need">{{ t("work.track.needFiles", {
          files: describeFiles(missing, t("work.filesOr"), t("work.listSep"), t("work.anyFileLabel")),
        }) }}</small>
        <slot />
        <div v-if="stale" class="historical">
          <label><input v-model="confirmed" type="checkbox" :disabled="controlsLocked" />{{ t("work.receipts.confirmStale") }}</label>
          <input v-if="confirmed" v-model="note" :placeholder="t(replaced ? 'work.receipts.reason' : 'work.receipts.staleNote')" :aria-label="t(replaced ? 'work.receipts.reason' : 'work.receipts.staleNote')" :disabled="controlsLocked" />
        </div>
        <button type="button" class="btn sm delivery-submit" :class="modifiedWarning ? 'warm' : 'primary'"
          :disabled="controlsLocked || (!chosen.length && !attachments?.length && !step.step_open) || (stale && !confirmed)"
          @click="submit">{{ t(simulate ? "work.receipts.simulate" : modifiedWarning ? "work.receipts.override" : attachments?.length
            ? (chosen.length || step.step_open ? "work.receipts.supplement" : "work.track.submitDelivery")
            : "work.receipts.adopt") }}</button>
      </template>
    </component>
  </section>
</template>

<style scoped>
.http-warning { color: var(--danger, #b42318); font-weight: 700; flex-shrink: 0; }
.receipts { width: 100%; min-width: 0; text-align: left; font-size: 12px; line-height: 1.6; overflow-wrap: anywhere; }
.receipts > details { background: var(--surface-soft, #faf7f2); border: 1px solid #ece5d8; border-radius: 8px; padding: 8px 12px; }
.receipts-embedded { display: grid; gap: 6px; }
.receipts-embedded > .entry:first-child { margin-top: 0; border-block-start: none; }
summary { cursor: pointer; font-weight: 600; }
.entry { border-block-start: 1px solid var(--line, #dfd8ca); margin-top: 8px; padding-block: 8px 3px; }
.entry-adopted { background: rgba(32, 116, 72, 0.04); border-radius: 6px; padding: 8px 8px 4px; border-block-start: 1px solid rgba(32, 116, 72, 0.2); }
.entry-old { opacity: 0.82; }
.entry label { display: flex; gap: 6px; align-items: center; flex-wrap: nowrap; min-width: 0; }
.entry-selectable label { cursor: pointer; }
.entry .receipt-title { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; flex: 1 1 auto; }
.status-pill { flex-shrink: 0; font-size: 11px; line-height: 1.3; padding: 1px 6px; border-radius: 4px; font-weight: 500; white-space: nowrap; }
.status-pill.accepted { color: var(--ok, #207448); background: rgba(32, 116, 72, 0.1); }
.status-pill.pending { color: #8a4b12; background: rgba(182, 124, 52, 0.14); }
.status-pill.old { color: var(--muted, #645d53); background: rgba(120, 113, 108, 0.12); }
.older-group { margin-top: 8px; padding-top: 6px; border-top: 1px dashed var(--line, #dfd8ca); }
.older-group > summary { font-size: 11.5px; color: var(--muted); font-weight: 500; }
.tech-meta { margin: 4px 0 6px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; color: var(--muted); }
.historical { background: #c7881512; border-inline-start: 3px solid #c78815; padding: 6px 9px; margin: 6px 0; }
.historical label, .need, .select-hint, .assistant-review-hint { display: block; margin-block: 6px; }
.select-hint { color: #8a4b12; font-weight: 500; }
.assistant-review-hint { color: var(--muted); font-weight: 500; }
.need { color: #82430e; }
.historical input:not([type=checkbox]) { width: 100%; }
.entry input, .historical input[type=checkbox] { width: auto; accent-color: currentColor; }
.entry summary { color: var(--muted); font-weight: normal; }
.accepted { color: var(--ok, #207448); }
.modified { color: var(--danger, #993813); padding: 6px 9px; margin-bottom: 6px; border-inline-start: 3px solid; background: #cf621015; }
pre { max-height: 225px; overflow: auto; padding: 8px; background: #968a7514; white-space: pre-wrap; word-break: break-all; user-select: text; }
.btn { margin-top: 6px; max-width: 100%; white-space: normal; }
</style>
