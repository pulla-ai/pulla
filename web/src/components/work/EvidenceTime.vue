<script setup lang="ts">
import { computed } from "vue";
import { formatTime } from "../../api";
import { t } from "../../i18n";
import type { EvidenceTimeFields } from "../../workApi";

const props = defineProps<{
  item: EvidenceTimeFields & { kind?: string; provenance?: string | null };
  snapshot?: boolean;
}>();
const time = (iso: string) => formatTime(iso, undefined, true);
const facts = computed(() => {
  const v = props.item;
  const parts: string[] = [];
  const unknown = t("work.time.unknown");
  if (props.snapshot || v.captured_at || (v.kind === "capture" && v.provenance === "system_issued")) {
    parts.push(t("work.time.version") + " " + (v.snapshot_version ?? unknown),
      t("work.time.capture") + " " + (v.captured_at ? time(v.captured_at) : unknown));
  }
  if (v.sent_at) parts.push(t("work.time.sent") + " " + time(v.sent_at));
  if (v.executed_at || (v.kind === "action" && v.provenance === "system_issued"))
    parts.push(t("work.time.executed") + " " + (v.executed_at ? time(v.executed_at) : unknown));
  if (v.reconciled_at) parts.push(t("work.time.check") + " " + time(v.reconciled_at));
  if (v.recorded_at && v.recorded_at !== v.captured_at)
    parts.push(t("work.time.recorded") + " " + time(v.recorded_at));
  if (v.recorded_revision != null) parts.push(t("work.time.revision") + " #" + v.recorded_revision);
  return parts;
});
</script>

<template>
  <div v-if="facts.length || item.later_status" class="evidence-times">
    <span v-for="fact in facts" :key="fact">{{ fact }}</span>
    <strong v-if="item.later_status">{{ t(`work.time.${item.later_status}`) }}</strong>
  </div>
</template>

<style scoped>
.evidence-times { display: flex; flex-wrap: wrap; gap: 2px 14px; margin: 8px 0; font-size: 12px; line-height: 1.65; color: var(--muted); overflow-wrap: anywhere; }
.evidence-times strong { color: var(--accent); }
</style>
