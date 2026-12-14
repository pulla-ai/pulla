<script setup lang="ts">
import { computed } from "vue";
import { t } from "../../i18n";
import type { OrderOutcome } from "../../types/work";
import { outcomeNotes } from "../../utils/orderOutcome";

const props = defineProps<{ outcome?: OrderOutcome }>();
const notes = computed(() => outcomeNotes(
  props.outcome, flag => t(`work.outcome.${flag}`), text => t("work.outcome.child", { text }),
));
</script>

<template>
  <div v-if="notes.length" class="outcome-notes">
    <strong v-if="outcome?.endpoint">{{ outcome.endpoint }}</strong>
    <span v-for="note in notes" :key="note" class="tag">{{ note }}</span>
  </div>
</template>

<style scoped>
.outcome-notes { display: flex; flex-wrap: wrap; gap: 4px 6px; margin-block: 6px; }
.outcome-notes .tag { white-space: normal; overflow-wrap: anywhere; text-align: start; }
</style>
