<script setup lang="ts">
export type NavIconName =
  | "chat"
  | "orders"
  | "capabilities"
  | "jobs"
  | "files"
  | "settings"
  | "notifications"
  | "templates"
  | "connectors"
  | "skills"
  | "mcp"
  | "enterprise"
  | "menu"
  | "arrow-left"
  | "arrow-right"
  | "panel-left"
  | "panel-left-close"
  | "plus"
  | "paperclip"
  | "workbench"
  | "more"
  | "edit"
  | "expand"
  | "shrink"
  | "close"
  | "upload"
  | "download"
  | "pin"
  | "logout"
  | "history"
  | "trash"
  | "play"
  | "sliders"
  | "zap"
  | "lock"
  | "file-text"
  | "folder"
  | "arrow-up"
  | "refresh"
  | "layers"
  | "circle-dot"
  | "chevron-right"
  | "shield"
  | "copy"
  | "alert";

withDefaults(
  defineProps<{
    name: NavIconName;
    size?: number;
  }>(),
  { size: 16 },
);
</script>

<template>
  <svg
    class="nav-icon"
    :width="size"
    :height="size"
    viewBox="0 0 20 20"
    fill="none"
    stroke="currentColor"
    stroke-width="1.6"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <template v-if="name === 'chat'">
      <path d="M4.2 5.2A2.2 2.2 0 0 1 6.4 3h7.2a2.2 2.2 0 0 1 2.2 2.2v6.6A2.2 2.2 0 0 1 13.6 14H8.4l-3.2 2.6V14h-.4A1.6 1.6 0 0 1 3.2 12.4V5.2Z" />
      <path d="M7 7.6h6M7 10.4h3.8" />
    </template>
    <template v-else-if="name === 'orders'">
      <rect x="3.5" y="3" width="13" height="14" rx="2" />
      <path d="M6.8 7h6.4M6.8 10h6.4M6.8 13h3.8" />
    </template>
    <template v-else-if="name === 'capabilities'">
      <path d="M10 2.8 12.1 7l4.6.7-3.3 3.2.8 4.6L10 13.3l-4.2 2.2.8-4.6L3.3 7.7 7.9 7 10 2.8Z" />
    </template>
    <template v-else-if="name === 'jobs'">
      <circle cx="10" cy="10" r="6.8" />
      <path d="M10 6.2V10l2.6 1.6" />
    </template>
    <template v-else-if="name === 'files'">
      <path d="M3.2 5.5A1.8 1.8 0 0 1 5 3.7h3.2l1.6 1.8H15a1.8 1.8 0 0 1 1.8 1.8v7.2a1.8 1.8 0 0 1-1.8 1.8H5a1.8 1.8 0 0 1-1.8-1.8V5.5Z" />
    </template>
    <template v-else-if="name === 'settings'">
      <circle cx="10" cy="10" r="2.6" />
      <path d="M10 3.2v1.6M10 15.2v1.6M3.2 10h1.6M15.2 10h1.6M5.2 5.2l1.1 1.1M13.7 13.7l1.1 1.1M14.8 5.2l-1.1 1.1M6.3 13.7l-1.1 1.1" />
    </template>
    <template v-else-if="name === 'notifications'">
      <path d="M14.8 13.2H5.2l1.1-1.5V8.8a3.7 3.7 0 1 1 7.4 0v2.9l1.1 1.5Z" />
      <path d="M8.5 15.6a1.7 1.7 0 0 0 3 0" />
    </template>
    <template v-else-if="name === 'templates'">
      <rect x="3.2" y="3.2" width="5.4" height="5.4" rx="1.2" />
      <rect x="11.4" y="3.2" width="5.4" height="5.4" rx="1.2" />
      <rect x="3.2" y="11.4" width="5.4" height="5.4" rx="1.2" />
      <rect x="11.4" y="11.4" width="5.4" height="5.4" rx="1.2" />
    </template>
    <template v-else-if="name === 'connectors'">
      <path d="M7.5 12.5 12.5 7.5" />
      <path d="M8.4 6.2 10 4.6a2.8 2.8 0 0 1 4 4l-1.6 1.6" />
      <path d="M11.6 13.8 10 15.4a2.8 2.8 0 0 1-4-4l1.6-1.6" />
    </template>
    <template v-else-if="name === 'skills'">
      <path d="M4.2 4.5h9.2a2 2 0 0 1 2 2v9H6.2a2 2 0 0 0-2 2v-13Z" />
      <path d="M4.2 15.5a2 2 0 0 1 2-2h9.2" />
    </template>
    <template v-else-if="name === 'mcp'">
      <circle cx="5.2" cy="10" r="2" />
      <circle cx="14.8" cy="5.6" r="2" />
      <circle cx="14.8" cy="14.4" r="2" />
      <path d="M7.1 9.2 12.9 6.4M7.1 10.8l5.8 2.8" />
    </template>
    <template v-else-if="name === 'enterprise'">
      <path d="M4 16.5V4.8a1.3 1.3 0 0 1 1.3-1.3h5.4A1.3 1.3 0 0 1 12 4.8v11.7" />
      <path d="M12 8.2h2.7A1.3 1.3 0 0 1 16 9.5v7" />
      <path d="M2.8 16.5h14.4M6.8 6.8h2.4M6.8 9.8h2.4M6.8 12.8h2.4" />
    </template>
    <template v-else-if="name === 'menu'">
      <path d="M3.5 5.5h13M3.5 10h13M3.5 14.5h13" />
    </template>
    <template v-else-if="name === 'arrow-left'">
      <path d="M15.5 10h-11M8.8 5.8 4.5 10l4.3 4.2" />
    </template>
    <template v-else-if="name === 'arrow-right'">
      <path d="M4.5 10h11M11.2 5.8 15.5 10l-4.3 4.2" />
    </template>
    <template v-else-if="name === 'panel-left'">
      <rect x="3" y="3.5" width="14" height="13" rx="2" />
      <path d="M7.8 3.5v13" />
      <path d="M11 8l2 2-2 2" />
    </template>
    <template v-else-if="name === 'panel-left-close'">
      <rect x="3" y="3.5" width="14" height="13" rx="2" />
      <path d="M7.8 3.5v13" />
      <path d="M12.6 8l-2 2 2 2" />
    </template>
    <template v-else-if="name === 'plus'">
      <path d="M10 4.2v11.6M4.2 10h11.6" />
    </template>
    <template v-else-if="name === 'paperclip'">
      <path d="m14.8 9.4-5.4 5.4a3.4 3.4 0 0 1-4.8-4.8l6.1-6.1a2.2 2.2 0 1 1 3.1 3.1l-6.1 6.1a1 1 0 0 1-1.4-1.4l5.4-5.4" />
    </template>
    <template v-else-if="name === 'workbench'">
      <rect x="3" y="3.5" width="14" height="13" rx="2" />
      <path d="M12.2 3.5v13" />
    </template>
    <template v-else-if="name === 'more'">
      <circle cx="5" cy="10" r="1.2" fill="currentColor" stroke="none" />
      <circle cx="10" cy="10" r="1.2" fill="currentColor" stroke="none" />
      <circle cx="15" cy="10" r="1.2" fill="currentColor" stroke="none" />
    </template>
    <template v-else-if="name === 'edit'">
      <path d="M13.6 3.8a1.8 1.8 0 0 1 2.6 2.6l-8.4 8.4-3.4.9.9-3.4 8.3-8.5Z" />
    </template>
    <template v-else-if="name === 'expand'">
      <path d="M12.2 3.8h4v4M7.8 16.2h-4v-4M16.2 3.8l-4.6 4.6M3.8 16.2l4.6-4.6" />
    </template>
    <template v-else-if="name === 'shrink'">
      <path d="M11.6 8.4h4v-4M8.4 11.6h-4v4M16.2 3.8l-4.6 4.6M3.8 16.2l4.6-4.6" />
    </template>
    <template v-else-if="name === 'close'">
      <path d="M5.5 5.5 14.5 14.5M14.5 5.5 5.5 14.5" />
    </template>
    <template v-else-if="name === 'upload'">
      <path d="M10 13V4.2M6.5 7.5 10 4l3.5 3.5M4 13.5v1.8A1.2 1.2 0 0 0 5.2 16.5h9.6a1.2 1.2 0 0 0 1.2-1.2v-1.8" />
    </template>
    <template v-else-if="name === 'download'">
      <path d="M10 4v8.8M6.5 9.5 10 13l3.5-3.5M4 13.5v1.8A1.2 1.2 0 0 0 5.2 16.5h9.6a1.2 1.2 0 0 0 1.2-1.2v-1.8" />
    </template>
    <template v-else-if="name === 'pin'">
      <path d="M11.8 3.6 16.4 8.2l-1.2 1.2-1.4-.4-2.6 2.6.6 2.2-1.1 1.1-2.5-2.5-3.4 3.4M7.8 12.2 5.3 9.7l1.1-1.1 2.2.6 2.6-2.6-.4-1.4 1-1.6Z" />
    </template>
    <template v-else-if="name === 'logout'">
      <path d="M8.5 16.2H5.2A1.7 1.7 0 0 1 3.5 14.5v-9A1.7 1.7 0 0 1 5.2 3.8h3.3M13 13.2 16.5 10 13 6.8M16.2 10H8" />
    </template>
    <template v-else-if="name === 'history'">
      <path d="M4.2 10a5.8 5.8 0 1 0 1.6-4M4.2 4.2v2.6h2.6M10 6.8V10l2.2 1.4" />
    </template>
    <template v-else-if="name === 'trash'">
      <path d="M4.5 5.8h11M7.8 5.8V4.2a1 1 0 0 1 1-1h2.4a1 1 0 0 1 1 1v1.6M6 5.8l.7 9.6a1.2 1.2 0 0 0 1.2 1.1h4.2a1.2 1.2 0 0 0 1.2-1.1l.7-9.6" />
    </template>
    <template v-else-if="name === 'play'">
      <path d="M6.8 5.2 14.8 10l-8 4.8V5.2Z" />
    </template>
    <template v-else-if="name === 'sliders'">
      <path d="M4 6.2h8M14.5 6.2H16M4 13.8h3.5M10 13.8h6" />
      <circle cx="13.2" cy="6.2" r="1.5" />
      <circle cx="8.8" cy="13.8" r="1.5" />
    </template>
    <template v-else-if="name === 'zap'">
      <path d="M11 2.8 4.8 11h4.8l-.6 6.2L15.2 9h-4.8l.6-6.2Z" />
    </template>
    <template v-else-if="name === 'lock'">
      <rect x="4.5" y="9" width="11" height="7.5" rx="1.6" />
      <path d="M7 9V6.6a3 3 0 0 1 6 0V9" />
    </template>
    <template v-else-if="name === 'file-text'">
      <path d="M5.2 3.2h6.6l3 3v10.6a1.2 1.2 0 0 1-1.2 1.2H5.2A1.2 1.2 0 0 1 4 16.8V4.4a1.2 1.2 0 0 1 1.2-1.2Z" />
      <path d="M11.6 3.2v3.2h3.2M7 10h6M7 13h4" />
    </template>
    <template v-else-if="name === 'folder'">
      <path d="M3.2 5.5A1.6 1.6 0 0 1 4.8 3.9h3.4l1.4 1.6h5.6a1.6 1.6 0 0 1 1.6 1.6v7.4a1.6 1.6 0 0 1-1.6 1.6H4.8a1.6 1.6 0 0 1-1.6-1.6V5.5Z" />
    </template>
    <template v-else-if="name === 'arrow-up'">
      <path d="M10 15.5V4.8M5.8 8.8 10 4.5l4.2 4.3" />
    </template>
    <template v-else-if="name === 'refresh'">
      <path d="M15.8 10a5.8 5.8 0 1 1-1.4-3.8" />
      <path d="M15.8 4.2v2.8h-2.8" />
    </template>
    <template v-else-if="name === 'layers'">
      <path d="M10 3.6 3.6 7l6.4 3.4L16.4 7 10 3.6Z" />
      <path d="M3.6 10.2 10 13.6l6.4-3.4M3.6 13.4 10 16.8l6.4-3.4" />
    </template>
    <template v-else-if="name === 'circle-dot'">
      <circle cx="10" cy="10" r="6.2" />
      <circle cx="10" cy="10" r="2" fill="currentColor" stroke="none" />
    </template>
    <template v-else-if="name === 'chevron-right'">
      <path d="m7.6 5.2 4.8 4.8-4.8 4.8" />
    </template>
    <template v-else-if="name === 'shield'">
      <path d="M10 17.5s6-2.8 6-7.4V5.2L10 2.8 4 5.2v4.9c0 4.6 6 7.4 6 7.4Z" />
      <path d="m7.6 10.1 1.6 1.6 3.3-3.4" />
    </template>
    <template v-else-if="name === 'copy'">
      <rect x="7.4" y="7.4" width="9.4" height="9.4" rx="1.6" />
      <path d="M4.8 12.6H4.2a1.4 1.4 0 0 1-1.4-1.4V4.2a1.4 1.4 0 0 1 1.4-1.4h7a1.4 1.4 0 0 1 1.4 1.4v.6" />
    </template>
    <template v-else-if="name === 'alert'">
      <path d="M8.8 3.9 2.7 14.5a1.4 1.4 0 0 0 1.2 2.1h12.2a1.4 1.4 0 0 0 1.2-2.1L11.2 3.9a1.4 1.4 0 0 0-2.4 0Z" />
      <path d="M10 8v3.2" />
      <circle cx="10" cy="13.7" r="0.8" fill="currentColor" stroke="none" />
    </template>
  </svg>
</template>

<style scoped>
.nav-icon {
  display: inline-block;
  flex-shrink: 0;
  vertical-align: middle;
}
</style>
