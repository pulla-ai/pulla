<script setup lang="ts">
import EvidenceTime from "./EvidenceTime.vue";
import { computed } from "vue";
import { t } from "../../i18n";
import { actionPreviewRows, type Order } from "../../workApi";

const props = defineProps<{ preview: NonNullable<Order["preview"]> }>();
const proposed = computed(() => actionPreviewRows(props.preview.prepared));
const snapshot = computed(() => {
  const rows: { label: string; value: string; detail: boolean }[] = [];
  function add(label: string, value: unknown, depth: number) {
    if (value == null || label === "receipt_document") return;
    if (typeof value === "object" && !Array.isArray(value) && depth === 0) {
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
  <p v-if="preview.target?.system || preview.target?.identifier" class="action-target">
    <strong>{{ preview.target.system }}</strong> <span>{{ preview.target.identifier }}</span>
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
        <template v-for="r in proposed" :key="r.label">
          <dt>{{ r.label }}</dt><dd>{{ r.value }}<details v-if="r.content !== undefined"><summary>{{ t("work.compare.viewFileContent") }}</summary><pre>{{ r.content }}</pre></details></dd>
        </template>
      </dl>
    </section>
  </div>
</template>

<style scoped>
.action-target { display: flex; flex-wrap: wrap; gap: 10px; overflow-wrap: anywhere; }
.compare { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(180px, 100%), 1fr)); gap: 12px; }
.compare section { background: var(--paper); border: 1px solid var(--line); padding: 12px; border-radius: 8px; min-width: 0; }
dl { margin: 6px 0; }
dt { color: var(--muted); font-size: 12px; }
dd { margin: 2px 0 8px; overflow-wrap: anywhere; white-space: pre-wrap; }
pre { white-space: pre-wrap; max-height: 14rem; overflow: auto; }
</style>
