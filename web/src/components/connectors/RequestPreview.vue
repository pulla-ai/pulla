<script setup lang="ts">
import { t } from "../../i18n";
defineProps<{ requests?: Record<string, any>[] }>();
</script>
<template><details v-if="requests?.length"><summary>{{ t("connector.requestPreviewTitle") }}</summary>
  <article v-for="(r,i) in requests" :key="i"><strong>{{ r.method }}</strong> <code>{{ r.url }}</code>
    <p class="hint"><span v-if="r.status_code != null">HTTP {{ r.status_code }} · </span>{{ r.latency_ms != null ? r.latency_ms + ' ms' : '' }}</p>
    <pre v-if="r.params">{{ JSON.stringify(r.params,null,2) }}</pre><pre v-if="r.payload != null">{{ JSON.stringify(r.payload,null,2) }}</pre>
  </article></details></template>
<style scoped>code,pre{overflow-wrap:anywhere;white-space:pre-wrap}article{padding:8px 0}</style>
