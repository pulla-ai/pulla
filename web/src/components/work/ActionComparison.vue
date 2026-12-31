<script setup lang="ts">
import EvidenceTime from "./EvidenceTime.vue";
import StructuredValuePreview from "./StructuredValuePreview.vue";
import { computed } from "vue";
import { t } from "../../i18n";
import { actionPreviewRows, type Order } from "../../workApi";
import { extractPreparedPayload, inspectStructuredValue } from "../../utils/structuredPreview";

const props = defineProps<{ preview: NonNullable<Order["preview"]> }>();
const proposed = computed(() => actionPreviewRows(props.preview.prepared, props.preview.parameter_sources));
const payload = computed(() => extractPreparedPayload(props.preview.prepared as Record<string, any> | undefined));
const agentSummary = computed(() => {
  const prepared = props.preview.prepared as Record<string, any> | undefined;
  const text = typeof prepared?.summary === "string" ? prepared.summary.trim() : "";
  if (!text) return "";
  if (proposed.value.length === 1 && !proposed.value[0].name && proposed.value[0].value.trim() === text) {
    return "";
  }
  return text;
});

function rowRaw(name?: string): unknown {
  return name ? payload.value[name] : undefined;
}

function isStructured(value: unknown): boolean {
  return inspectStructuredValue(value).kind !== "scalar";
}

const snapshot = computed(() => {
  const rows: { label: string; raw: unknown; scalar: string; detail: boolean }[] = [];
  function add(label: string, value: unknown, depth: number) {
    if (value === undefined) return;
    if (value && typeof value === "object" && !Array.isArray(value) && Object.keys(value).length && depth === 0) {
      for (const [key, nested] of Object.entries(value)) add(label + "." + key, nested, depth + 1);
      return;
    }
    const detail = isStructured(value);
    rows.push({ label, raw: value, scalar: detail ? "" : String(value), detail });
  }
  for (const [key, value] of Object.entries(props.preview.current_snapshot || {})) add(key, value, 0);
  return rows;
});

const targetSystem = computed(() => {
  const sys = (props.preview.target?.system || "").trim();
  if (!sys || sys === "starters") return "";
  return sys;
});

const rawScalarEntries = computed(() => {
  const entries: { key: string; value: string }[] = [];
  for (const r of proposed.value) {
    if (!r.name || r.content !== undefined) continue;
    const raw = rowRaw(r.name);
    if (isStructured(raw)) continue;
    const text = r.rawValue ?? r.value;
    entries.push({ key: r.name, value: text });
  }
  return entries;
});
</script>

<template>
  <p v-if="targetSystem || preview.target?.identifier" class="action-target">
    <strong v-if="targetSystem">{{ targetSystem }}</strong>
    <span v-if="preview.target?.identifier">{{ preview.target.identifier }}</span>
  </p>
  <p v-if="preview.current_snapshot == null" class="hint">{{ t("work.compare.noSnapshot") }}</p>
  <div class="compare">
    <section v-if="preview.current_snapshot != null">
      <strong>{{ t("work.compare.beforeTitle") }}</strong>
      <EvidenceTime :item="preview.snapshot_metadata || {}" snapshot />
      <p v-if="!snapshot.length" class="hint">{{ t("work.compare.beforeEmptyHint") }}</p>
      <dl v-else class="param-scroll">
        <template v-for="r in snapshot" :key="r.label">
          <dt>{{ r.label }}</dt>
          <dd>
            <details v-if="r.detail">
              <summary>{{ t("work.compare.viewContent") }}</summary>
              <StructuredValuePreview :value="r.raw" :submit-scope="false" />
            </details>
            <template v-else>{{ r.scalar }}</template>
          </dd>
        </template>
      </dl>
    </section>
    <section>
      <strong>{{ t("work.compare.afterTitle") }}</strong>
      <div v-if="agentSummary" class="agent-summary">
        <span class="agent-summary-label">{{ t("work.compare.agentSummary") }}</span>
        <p>{{ agentSummary }}</p>
      </div>
      <dl class="param-scroll">
        <template v-for="r in proposed" :key="r.name || r.label">
          <dt class="param-head">
            <span>{{ r.label }}</span>
            <span
              v-if="r.sourceLabel"
              class="source-tag"
              :class="r.sourceOrigin === 'proposal' ? 'is-proposal' : 'is-bound'"
            >{{ r.sourceLabel }}</span>
          </dt>
          <dd>
            <span v-if="r.name && preview.previous_values?.[r.name] !== undefined" class="hint">
              {{ t("work.compare.previous") }} {{ preview.previous_values[r.name] }} →
            </span>
            <template v-if="r.content !== undefined">
              <span class="param-val">{{ r.value }}</span>
              <span v-if="r.unit" class="param-unit">{{ r.unit }}</span>
              <details>
                <summary>{{ t("work.compare.viewFileContent") }}</summary>
                <StructuredValuePreview :value="r.content" :submit-scope="true" />
              </details>
            </template>
            <template v-else-if="r.name && isStructured(rowRaw(r.name))">
              <StructuredValuePreview :value="rowRaw(r.name)" :submit-scope="true" />
            </template>
            <template v-else>
              <span class="param-val">{{ r.value }}</span>
              <span v-if="r.unit" class="param-unit">{{ r.unit }}</span>
            </template>
          </dd>
        </template>
      </dl>
      <details v-if="rawScalarEntries.length" class="raw-params-details">
        <summary>{{ t("work.compare.rawParamsSummary") }}</summary>
        <dl class="raw-params-list">
          <template v-for="entry in rawScalarEntries" :key="entry.key">
            <dt>{{ entry.key }}</dt>
            <dd>{{ entry.value }}</dd>
          </template>
        </dl>
      </details>
    </section>
  </div>
</template>

<style scoped>
.action-target { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; overflow-wrap: anywhere; }
.compare { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(220px, 100%), 1fr)); gap: 12px; }
.compare section { background: var(--paper); border: 1px solid var(--line); padding: 12px; border-radius: 8px; min-width: 0; }
.agent-summary { margin: 8px 0; padding: 8px 10px; border-radius: 6px; border-left: 3px solid var(--brand, #b67c34); background: rgba(182, 124, 52, 0.08); }
.agent-summary-label { display: block; font-size: 11px; font-weight: 600; color: #8c5319; margin-bottom: 2px; }
.agent-summary p { margin: 0; font-size: 12.5px; line-height: 1.5; white-space: pre-wrap; overflow-wrap: anywhere; }
dl { margin: 6px 0; }
.param-scroll { max-height: min(44vh, 340px); overflow-y: auto; padding-right: 4px; overscroll-behavior: contain; }
dt { color: var(--muted); font-size: 12px; }
.param-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.source-tag { font-size: 11px; line-height: 1.3; padding: 1px 6px; border-radius: 4px; font-weight: 500; }
.source-tag.is-proposal { background: rgba(182, 124, 52, 0.14); color: #8c5319; }
.source-tag.is-bound { background: rgba(120, 113, 108, 0.12); color: var(--muted); }
dd { margin: 2px 0 8px; overflow-wrap: anywhere; white-space: pre-wrap; }
.param-unit { margin-left: 4px; color: var(--muted); font-size: 12px; }
.raw-params-details { margin-top: 8px; padding-top: 6px; border-top: 1px dashed var(--line); font-size: 11.5px; color: var(--muted); }
.raw-params-details summary { cursor: pointer; }
.raw-params-list { margin: 6px 0 0; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; }
.raw-params-list dt { font-size: 11px; }
.raw-params-list dd { margin: 1px 0 6px; color: var(--ink); }
pre { white-space: pre-wrap; max-height: 14rem; overflow: auto; }
</style>
