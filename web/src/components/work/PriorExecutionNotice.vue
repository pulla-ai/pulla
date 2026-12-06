<script setup lang="ts">
import { formatTime } from "../../api";
import { t } from "../../i18n";
import type { PriorExecutions } from "../../workApi";
defineProps<{ prior?: PriorExecutions | null }>();
</script>
<template>
  <div v-if="prior?.count" class="prior-execution" role="alert">
    <strong>{{ t("work.prior.heading", { count: prior.count }) }}</strong>
    <p>{{ t("work.prior.latest", { summary: prior.summary || t("work.prior.defaultSummary") }) }}<template v-if="prior.at"> · {{ formatTime(prior.at) }}</template></p>
    <p>{{ t("work.prior.warning") }}</p>
  </div>
</template>
<style scoped>
.prior-execution { margin-bottom: 12px; padding: 12px 14px; border: 1px solid #dba969; border-radius: 10px; background: #fff6e8; color: #805016; font-size: 13px; line-height: 1.6; overflow-wrap: anywhere; }
.prior-execution p { margin: 4px 0 0; }
</style>
