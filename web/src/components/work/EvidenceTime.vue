<script setup lang="ts">
import { computed } from "vue";
import { formatTime, formatTimeWithZone } from "../../api";
import { t } from "../../i18n";
import type { EvidenceTimeFields } from "../../workApi";

const props = defineProps<{
  item: EvidenceTimeFields & { kind?: string; provenance?: string | null };
  snapshot?: boolean;
}>();
const time = (iso: string) => formatTime(iso, undefined, false);
const fullTime = (iso?: string) => (iso ? formatTimeWithZone(iso, undefined, true) : undefined);
const facts = computed(() => {
  const v = props.item;
  const parts: { text: string; title?: string }[] = [];
  const unknown = t("work.time.unknown");
  if (props.snapshot || v.captured_at || (v.kind === "capture" && v.provenance === "system_issued")) {
    parts.push({
      text: t("work.time.capture") + " " + (v.captured_at ? time(v.captured_at) : unknown),
      title: fullTime(v.captured_at),
    });
  }
  if (v.sent_at) parts.push({ text: t("work.time.sent") + " " + time(v.sent_at), title: fullTime(v.sent_at) });
  if (v.executed_at) parts.push({ text: t("work.time.executed") + " " + time(v.executed_at), title: fullTime(v.executed_at) });
  if (v.reconciled_at) parts.push({ text: t("work.time.check") + " " + time(v.reconciled_at), title: fullTime(v.reconciled_at) });
  if (v.recorded_at && v.recorded_at !== v.captured_at)
    parts.push({ text: t("work.time.recorded") + " " + time(v.recorded_at), title: fullTime(v.recorded_at) });
  if (v.recorded_revision != null) parts.push({ text: t("work.time.revision") + " #" + v.recorded_revision });
  return parts;
});
</script>

<template>
  <div v-if="facts.length || item.later_status" class="evidence-times">
    <span v-for="fact in facts" :key="fact.text" :title="fact.title">{{ fact.text }}</span>
    <strong v-if="item.later_status">{{ t(`work.time.${item.later_status}`) }}</strong>
  </div>
</template>

<style scoped>
.evidence-times { display: flex; flex-wrap: wrap; gap: 2px 14px; margin: 8px 0; font-size: 12px; line-height: 1.65; color: var(--muted); overflow-wrap: anywhere; }
.evidence-times strong { color: var(--accent); }
</style>
