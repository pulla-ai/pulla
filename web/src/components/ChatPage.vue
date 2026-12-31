<script setup lang="ts">
import { computed, onMounted, onUnmounted, provide, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import SessionList from "./SessionList.vue";
import Workbench from "./Workbench.vue";
import { t } from "../i18n";
import { chatRenameKey } from "../utils/chatHistory";

const props = defineProps<{ sessionId?: string }>();
const route = useRoute();
const router = useRouter();
const listRef = ref<InstanceType<typeof SessionList> | null>(null);
const narrowScreen = ref(typeof window !== "undefined" && window.innerWidth <= 720);
const narrow = () => window.innerWidth <= 720;
// On narrow screens the list starts closed so the conversation can use the full width.
const collapsed = ref(narrow() || localStorage.getItem("pulla.sidebarCollapsed") === "1");
const currentId = computed(() => {
  const id = (route.params.sessionId as string) || props.sessionId || "";
  return id === "new" ? "" : id;
});

function onWorkbenchPanelOpen(open: boolean) {
  // On standard laptop viewports (<1440px), auto-collapse the session history sidebar
  // when the right-hand workbench opens so chat messages and the composer bar never get squeezed or overlapped.
  if (open && window.innerWidth < 1440 && !collapsed.value) {
    collapsed.value = true;
  }
}

function toggle() {
  collapsed.value = !collapsed.value;
  if (!narrow()) localStorage.setItem("pulla.sidebarCollapsed", collapsed.value ? "1" : "0");
}

function openSession(id: string) {
  if (narrow()) collapsed.value = true;
  if (id) {
    router.push(`/chat/${id}`);
  } else {
    router.push("/chat/new");
  }
}

function onCreated(id: string) {
  openSession(id);
}

function onDeleted() {
  router.push("/chat/new");
}

function syncNarrow() {
  const next = narrow();
  if (next !== narrowScreen.value) {
    narrowScreen.value = next;
    collapsed.value = next || localStorage.getItem("pulla.sidebarCollapsed") === "1";
  }
}

onMounted(() => {
  syncNarrow();
  window.addEventListener("resize", syncNarrow);
});
onUnmounted(() => window.removeEventListener("resize", syncNarrow));

watch(currentId, () => { if (narrowScreen.value) collapsed.value = true; });

const renameOwner = ref("");
provide(chatRenameKey, {
  sidebarTitle: ref(null),
  claim(key: string) {
    if (renameOwner.value && renameOwner.value !== key) return false;
    renameOwner.value = key;
    return true;
  },
  release(key: string) {
    if (renameOwner.value === key) renameOwner.value = "";
  },
});
</script>

<template>
  <div class="chat-page" :class="{ 'sidebar-collapsed': collapsed }">
    <Teleport v-if="narrowScreen" defer to="#mobile-chat-actions">
      <button class="btn ghost menu-btn" type="button" aria-controls="chat-session-list" :aria-expanded="!collapsed" @click="toggle">{{ t("chat.sessionList") }}</button>
    </Teleport>
    <button v-if="narrowScreen && !collapsed" class="session-list-backdrop" type="button" :aria-label="t('chat.collapseSessions')" @click="toggle"></button>
    <SessionList
      id="chat-session-list"
      ref="listRef"
      layout="sidebar"
      :collapsed="collapsed"
      :active-id="currentId"
      @open="openSession"
      @toggle="toggle"
      @compose="openSession('')"
    />
    <Workbench :session-id="currentId" @deleted="onDeleted" @created="onCreated" @changed="listRef?.load()" @panel-open="onWorkbenchPanelOpen" />
  </div>
</template>
