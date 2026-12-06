<script setup lang="ts">
import { computed } from 'vue';
import { useRoute } from 'vue-router';
import FileManager from './files/FileManager.vue';
const route = useRoute();
const path = computed(() => typeof route.query.path === 'string' ? route.query.path : undefined);
const sessionId = computed(() => typeof route.query.session === 'string' ? route.query.session : undefined);
</script>
<template><div class="files-page"><FileManager :initial-path="path" :session-id="sessionId" /></div></template>
<style scoped>.files-page{height:100%;min-height:0;overflow:hidden;padding:20px;display:flex}.files-page :deep(.fm){flex:1;min-width:0;border:1px solid var(--line);border-radius:16px;box-shadow:0 4px 24px #30281705}@media(max-width:700px){.files-page{padding:8px}}.files-page :deep(.fm:not(.compact)) { background: transparent; border: 0; border-radius: 0; box-shadow: none; } .files-page :deep(.fm-heading) { padding-inline: 0; border: 0; } .files-page :deep(.fm-layout) { background: var(--card); border: 1px solid var(--line); border-radius: 12px; overflow:hidden; }</style>
