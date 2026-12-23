<script setup lang="ts">
import { computed, inject, onMounted, onUnmounted, ref, watch } from "vue";
import { api, formatTime, type ChatSessionSummary } from "../api";
import { sessionBusiness } from "../utils/sessionLabel";
import { chatSearchKey } from "../utils/chatHistory";
import { t } from "../i18n";

const props = withDefaults(
  defineProps<{ layout?: "table" | "sidebar"; collapsed?: boolean; activeId?: string }>(),
  { layout: "sidebar", collapsed: false, activeId: "" },
);
const emit = defineEmits<{ open: [id: string]; toggle: []; compose: [] }>();
const renameLock = inject<{ claim: (key: string) => boolean; release: (key: string) => void } | null>("pulla-rename", null);

const items = ref<ChatSessionSummary[]>([]);
const error = ref("");
const loading = ref(false);
const query = ref("");
const editingId = ref("");
const titleDraft = ref("");
const showArchived = ref(false);
const menuId = ref("");
const confirmDeleteId = ref("");
const deletingId = ref("");
let timer: ReturnType<typeof setTimeout> | null = null;

const active = computed(() => items.value.filter((item) => !item.archived));
const archived = computed(() => items.value.filter((item) => item.archived));
const emptyLabel = computed(() => (query.value.trim() ? t("chat.emptySearch") : t("chat.emptyList")));

function previewOf(item: ChatSessionSummary) {
  if (item.match) return item.match;
  const parts: string[] = [];
  if (item.source === "job") parts.push(t("chat.sourceJob"));
  const preview = (item.preview || "").trim();
  const title = (item.title || "").trim();
  const body =
    !preview || preview === title || title.startsWith(preview) || preview.startsWith(title)
      ? formatTime(item.updated_at)
      : preview;
  parts.push(body);
  return parts.join(" · ");
}

let requestId = 0;
async function load() {
  const id = ++requestId;
  loading.value = true;
  error.value = "";
  try {
    const sessionRes = await api.listSessions(query.value.trim(), "");
    if (id === requestId) items.value = sessionRes.sessions;
  } catch (item) {
    if (id === requestId) error.value = item instanceof Error ? item.message : t("chat.loadFailed");
  } finally {
    if (id === requestId) loading.value = false;
  }
}

function onQuery() {
  if (timer) clearTimeout(timer);
  timer = setTimeout(load, 200);
}

const searchHit = inject(chatSearchKey, ref(null));
function openHit(item: ChatSessionSummary) {
  error.value = "";
  const q = query.value.trim();
  searchHit.value = q && item.match ? { id: item.id, q } : null;
  emit('open', item.id);
}

function compose() {
  error.value = "";
  emit("compose");
}

function startRename(item: ChatSessionSummary) {
  if (renameLock && !renameLock.claim("sidebar")) return;
  editingId.value = item.id;
  titleDraft.value = item.title;
}

function cancelRename() {
  editingId.value = "";
  titleDraft.value = "";
  renameLock?.release("sidebar");
}

async function saveRename(item: ChatSessionSummary) {
  if (editingId.value !== item.id) return;
  const title = titleDraft.value.trim();
  cancelRename();
  if (!title || title === item.title) return;
  error.value = "";
  try {
    const updated = await api.renameSession(item.id, title);
    items.value = items.value.map((row) =>
      row.id === item.id ? { ...row, title: updated.title, updated_at: updated.updated_at } : row,
    );
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("chat.renameFailed");
    await load();
  }
}

function toggleMenu(id: string) {
  error.value = "";
  menuId.value = menuId.value === id ? "" : id;
  confirmDeleteId.value = "";
}

function act(fn: () => void) {
  menuId.value = "";
  confirmDeleteId.value = "";
  fn();
}

function onDocClick(event: MouseEvent) {
  const target = event.target as HTMLElement | null;
  if (menuId.value && !target?.closest(".session-menu")) {
    menuId.value = "";
    confirmDeleteId.value = "";
  }
  if (!editingId.value) return;
  if (target?.closest(".rename-box")) return;
  cancelRename();
}

async function remove(item: ChatSessionSummary) {
  if (deletingId.value === item.id) return;
  deletingId.value = item.id;
  menuId.value = "";
  confirmDeleteId.value = "";
  error.value = "";
  // Invalidate any in-flight listSessions() response so it cannot resurrect the deleted row.
  ++requestId;
  try {
    await api.deleteSession(item.id);
    items.value = items.value.filter((row) => row.id !== item.id);
    if (props.activeId === item.id) emit("compose");
  } catch (err) {
    if ((err as { status?: number })?.status === 404) {
      items.value = items.value.filter((row) => row.id !== item.id);
      if (props.activeId === item.id) emit("compose");
    } else {
      error.value = err instanceof Error ? err.message : t("chat.deleteSessionFailed");
    }
  } finally {
    if (deletingId.value === item.id) deletingId.value = "";
  }
}

async function toggleFlag(item: ChatSessionSummary, flag: "pinned" | "archived") {
  const next = { [flag]: !item[flag] };
  try {
    const updated = await api.setSessionFlags(item.id, next);
    items.value = items.value.map((row) => (row.id === item.id ? { ...row, ...updated } : row));
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("chat.updateSessionFailed");
  }
}

watch(() => props.activeId, () => load());
onMounted(() => {
  load();
  document.addEventListener("mousedown", onDocClick);
});
onUnmounted(() => {
  document.removeEventListener("mousedown", onDocClick);
  if (timer) clearTimeout(timer);
});
defineExpose({ load });
</script>

<template>
  <aside v-if="layout === 'sidebar'" class="session-sidebar" :class="{ collapsed }">
    <div class="sidebar-head">
      <button
        class="btn ghost icon-btn"
        type="button"
        :title="collapsed ? t('chat.expandSessions') : t('chat.collapseSessions')"
        :aria-label="collapsed ? t('chat.expandSessions') : t('chat.collapseSessions')"
        @click="emit('toggle')"
      >
        {{ collapsed ? "»" : "«" }}
      </button>
      <button
        class="btn primary"
        :class="{ 'icon-btn': collapsed }"
        type="button"
        :title="t('chat.newChat')"
        :aria-label="t('chat.newChat')"
        @click="compose"
      >
        {{ collapsed ? "+" : t("chat.newChat") }}
      </button>
    </div>
    <template v-if="!collapsed">
      <input v-model="query" class="search" type="search" :placeholder="t('chat.searchPlaceholder')" @input="onQuery" />
      <p v-if="error" class="error">{{ error }}</p>
      <p v-else-if="loading" class="muted">{{ t("chat.loading") }}</p>
      <ul class="session-list">
        <li v-if="!active.length && !loading" class="muted empty-hint">{{ emptyLabel }}</li>
        <li v-for="item in active" :key="item.id" :class="{ active: item.id === activeId, pinned: item.pinned }">
          <div v-if="editingId === item.id" class="rename-box">
            <input v-model="titleDraft" class="title-edit" @keydown.enter.prevent="saveRename(item)" @keydown.escape="cancelRename" />
            <div class="rename-actions">
              <button class="btn primary compact" type="button" @click="saveRename(item)">{{ t("chat.confirm") }}</button>
              <button class="btn ghost compact" type="button" @click="cancelRename">{{ t("chat.cancel") }}</button>
            </div>
          </div>
          <template v-else>
            <button class="session-item" type="button" @click="openHit(item)">
              <strong><span v-if="item.pinned" class="pin-mark" :title="t('chat.pinnedTitle')">{{ t("chat.pinnedBadge") }}</span>{{ item.title }}</strong>
              <span v-if="item.work_brief" class="session-business" :title="sessionBusiness(item)">{{ sessionBusiness(item) }}</span>
              <span v-if="item.match || !item.work_brief" class="muted session-meta">{{ previewOf(item) }}</span>
            </button>
            <div class="session-menu">
              <button class="session-menu-btn" type="button" :aria-label="t('chat.moreActionsFor', { title: item.title })" :aria-expanded="menuId === item.id" @click.stop="toggleMenu(item.id)">⋯</button>
              <div v-if="menuId === item.id" class="chat-more-menu session-menu-list" role="menu">
                <button type="button" role="menuitem" @click="act(() => toggleFlag(item, 'pinned'))">{{ item.pinned ? t("chat.unpin") : t("chat.pin") }}</button>
                <button type="button" role="menuitem" @click="act(() => startRename(item))">{{ t("chat.rename") }}</button>
                <button type="button" role="menuitem" @click="act(() => toggleFlag(item, 'archived'))">{{ t("chat.archive") }}</button>
                <div v-if="confirmDeleteId === item.id" class="menu-confirm-box" @click.stop>
                  <p>{{ t("chat.deleteSessionConfirmMsg", { title: item.title }) }}</p>
                  <div class="menu-confirm-actions">
                    <button type="button" class="btn ghost compact" @click="confirmDeleteId = ''">{{ t("chat.cancel") }}</button>
                    <button type="button" class="btn danger compact" :disabled="deletingId === item.id" @click="remove(item)">{{ t("chat.confirmDelete") }}</button>
                  </div>
                </div>
                <button v-else type="button" role="menuitem" class="danger" @click.stop="confirmDeleteId = item.id">{{ t("chat.delete") }}</button>
              </div>
            </div>
          </template>
        </li>
      </ul>
      <div v-if="archived.length" class="archive-group">
        <button class="link-btn" type="button" @click="showArchived = !showArchived">
          {{ showArchived ? t("chat.hideArchived") : t("chat.archivedCount", { count: archived.length }) }}
        </button>
        <ul v-if="showArchived" class="session-list archived">
          <li v-for="item in archived" :key="item.id" :class="{ active: item.id === activeId }">
            <button class="session-item" type="button" @click="openHit(item)">
              <strong>{{ item.title }}</strong>
              <span v-if="item.work_brief" class="session-business" :title="sessionBusiness(item)">{{ sessionBusiness(item) }}</span>
              <span v-if="item.match || !item.work_brief" class="muted session-meta">{{ previewOf(item) }}</span>
            </button>
            <div class="session-menu">
              <button class="session-menu-btn" type="button" :aria-label="t('chat.moreActionsFor', { title: item.title })" :aria-expanded="menuId === item.id" @click.stop="toggleMenu(item.id)">⋯</button>
              <div v-if="menuId === item.id" class="chat-more-menu session-menu-list" role="menu">
                <button type="button" role="menuitem" @click="act(() => toggleFlag(item, 'archived'))">{{ t("chat.unarchive") }}</button>
                <div v-if="confirmDeleteId === item.id" class="menu-confirm-box" @click.stop>
                  <p>{{ t("chat.deleteSessionConfirmMsg", { title: item.title }) }}</p>
                  <div class="menu-confirm-actions">
                    <button type="button" class="btn ghost compact" @click="confirmDeleteId = ''">{{ t("chat.cancel") }}</button>
                    <button type="button" class="btn danger compact" :disabled="deletingId === item.id" @click="remove(item)">{{ t("chat.confirmDelete") }}</button>
                  </div>
                </div>
                <button v-else type="button" role="menuitem" class="danger" @click.stop="confirmDeleteId = item.id">{{ t("chat.delete") }}</button>
              </div>
            </div>
          </li>
        </ul>
      </div>
    </template>
  </aside>
  <section v-else class="page">
    <div class="page-head">
      <div>
        <h1 class="title">{{ t("chat.title") }}</h1>
      </div>
      <button class="btn primary" type="button" @click="compose">{{ t("chat.newChat") }}</button>
    </div>
  </section>
</template>

<style scoped>
.session-item .session-business {
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden;
  white-space: normal; overflow-wrap: anywhere; color: var(--muted); margin-top: 3px; font-size: 12px; line-height: 1.45;
}
</style>
