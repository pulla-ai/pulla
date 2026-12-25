<script setup lang="ts">
import EvidenceTime from "./EvidenceTime.vue";
import { computed } from "vue";
import { t } from "../../i18n";
import { actionPreviewRows, type Order } from "../../workApi";

const props = defineProps<{ preview: NonNullable<Order["preview"]> }>();
const proposed = computed(() => actionPreviewRows(props.preview.prepared, props.preview.parameter_sources));
const snapshot = computed(() => {
  const rows: { label: string; value: string; detail: boolean }[] = [];
  function add(label: string, value: unknown, depth: number) {
    if (value === undefined) return;
    if (value && typeof value === "object" && !Array.isArray(value) && Object.keys(value).length && depth === 0) {
      for (const [key, nested] of Object.entries(value)) add(label + "." + key, nested, depth + 1);
      return;
    }
    const detail = typeof value === "object";
    rows.push({ label, value: detail ? JSON.stringify(value, null, 2) : String(value), detail });
  }
  for (const [key, value] of Object.entries(props.preview.current_snapshot || {})) add(key, value, 0);
  return rows;
});

</script>

<template>
  <p v-if="preview.target?.system || preview.target?.identifier || preview.order_revision != null" class="action-target">
    <strong v-if="preview.target?.system">{{ preview.target.system }}</strong>
    <span v-if="preview.target?.identifier">{{ preview.target.identifier }}</span>
    <span v-if="preview.order_revision != null" class="rev-badge">r{{ preview.order_revision }}</span>
  </p>
  <p v-if="preview.current_snapshot == null" class="hint">{{ t("work.compare.noSnapshot") }}</p>
  <div class="compare">
    <section v-if="preview.current_snapshot != null">
      <strong>{{ t("work.compare.beforeTitle") }}</strong>
      <EvidenceTime :item="preview.snapshot_metadata || {}" snapshot />
      <p v-if="!snapshot.length" class="hint">{{ t("work.compare.beforeEmptyHint") }}</p>
      <dl v-else>
        <template v-for="r in snapshot" :key="r.label">
          <dt>{{ r.label }}</dt>
          <dd><details v-if="r.detail"><summary>{{ t("work.compare.viewContent") }}</summary><pre>{{ r.value }}</pre></details><template v-else>{{ r.value }}</template></dd>
        </template>
      </dl>
    </section>
    <section>
      <strong>{{ t("work.compare.afterTitle") }}</strong>
      <dl>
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
            <span class="param-val">{{ r.value }}</span>
            <span v-if="r.unit" class="param-unit">{{ r.unit }}</span>
            <details v-if="r.content !== undefined"><summary>{{ t("work.compare.viewFileContent") }}</summary><pre>{{ r.content }}</pre></details>
          </dd>
        </template>
      </dl>
    </section>
  </div>
</template>

<style scoped>
.action-target { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; overflow-wrap: anywhere; }
.rev-badge { font-size: 11px; line-height: 1.3; padding: 1px 6px; border-radius: 999px; background: rgba(120, 113, 108, 0.12); color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.compare { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(180px, 100%), 1fr)); gap: 12px; }
.compare section { background: var(--paper); border: 1px solid var(--line); padding: 12px; border-radius: 8px; min-width: 0; }
dl { margin: 6px 0; }
dt { color: var(--muted); font-size: 12px; }
.param-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.source-tag { font-size: 11px; line-height: 1.3; padding: 1px 6px; border-radius: 999px; font-weight: 500; }
.source-tag.is-proposal { background: rgba(182, 124, 52, 0.14); color: #8c5319; }
.source-tag.is-bound { background: rgba(120, 113, 108, 0.12); color: var(--muted); }
dd { margin: 2px 0 8px; overflow-wrap: anywhere; white-space: pre-wrap; }
.param-unit { margin-left: 4px; color: var(--muted); font-size: 12px; }
pre { white-space: pre-wrap; max-height: 14rem; overflow: auto; }
</style>
