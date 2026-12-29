<script setup lang="ts">
import { computed } from 'vue';
import { useRoute } from 'vue-router';
import FileManager from './files/FileManager.vue';
const route = useRoute();
const path = computed(() => typeof route.query.path === 'string' ? route.query.path : undefined);
const sessionId = computed(() => typeof route.query.session === 'string' ? route.query.session : undefined);
</script>
<template><div class="files-page"><FileManager :initial-path="path" :session-id="sessionId" /></div></template>
<style scoped>
.files-page { height: 100%; min-height: 0; overflow: hidden; padding: 28px 32px 24px; }
.files-page :deep(.fm) { background: transparent; border: 0; border-radius: 0; }
.files-page :deep(.fm-heading) { padding: 0 0 18px; border: 0; }
.files-page :deep(.fm-heading strong) { font-size: 22px; font-weight: 600; letter-spacing: -0.01em; }
.files-page :deep(.fm-layout) { background: var(--card); border: 1px solid var(--line); border-radius: 12px; overflow: hidden; }
@media (max-width: 700px) {
  .files-page { padding: 16px; }
  .files-page :deep(.fm-heading) { padding-bottom: 12px; }
}
</style>
