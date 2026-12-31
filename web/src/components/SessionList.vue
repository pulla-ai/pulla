<script setup lang="ts">
import { computed, inject, onMounted, onUnmounted, ref, watch } from "vue";
import { api, formatShortTime, formatTimeWithZone, type ChatSessionSummary } from "../api";
import { sessionBusiness } from "../utils/sessionLabel";
import { chatRenameKey, chatSearchKey, vSelectTitle, withSessionTitle } from "../utils/chatHistory";
import { t } from "../i18n";
import NavIcon from "./NavIcon.vue";

const props = withDefaults(
  defineProps<{ layout?: "table" | "sidebar"; collapsed?: boolean; activeId?: string }>(),
  { layout: "sidebar", collapsed: false, activeId: "" },
);
const emit = defineEmits<{ open: [id: string]; toggle: []; compose: [] }>();
const renameLock = inject(chatRenameKey, null);

const items = ref<ChatSessionSummary[]>([]);
const error = ref("");
const loading = ref(false);
const query = ref("");
const editingId = ref("");
const titleDraft = ref("");
const menuId = ref("");
const menuAbove = ref(false);
const confirmDeleteId = ref("");
const deletingId = ref("");
let timer: ReturnType<typeof setTimeout> | null = null;

const emptyLabel = computed(() => (query.value.trim() ? t("chat.emptySearch") : t("chat.emptyList")));

function previewOf(item: ChatSessionSummary) {
  if (item.match) return item.match;
  const parts: string[] = [];
  if (item.source === "job") parts.push(t("chat.sourceJob"));
  const preview = (item.preview || "").trim();
  const title = (item.title || "").trim();
  const body =
    !preview || preview === title || title.startsWith(preview) || preview.startsWith(title)
      ? formatShortTime(item.updated_at)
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
    const { id, title: savedTitle, updated_at, title_locked } = await api.renameSession(item.id, title);
    const updated = { id, title: savedTitle, updated_at, title_locked };
    items.value = items.value.map(row => withSessionTitle(row, updated));
    if (renameLock && id === props.activeId) renameLock.sidebarTitle.value = updated;
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("chat.renameFailed");
    await load();
  }
}

function toggleMenu(id: string, event: MouseEvent) {
  const button = event.currentTarget as HTMLElement;
  const pane = (button.closest(".session-list") || button.closest(".session-sidebar"))?.getBoundingClientRect();
  const rect = button.getBoundingClientRect();
  menuAbove.value = !!pane && pane.bottom - rect.bottom < 240 && rect.top - pane.top > pane.bottom - rect.bottom;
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

async function togglePin(item: ChatSessionSummary) {
  try {
    await api.setSessionFlags(item.id, { pinned: !item.pinned });
    await load();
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
        v-if="!collapsed"
        class="btn primary sidebar-new-btn"
        type="button"
        :title="t('chat.newChat')"
        :aria-label="t('chat.newChat')"
        @click="compose"
      >
        <NavIcon name="plus" :size="14" />
        <span>{{ t("chat.newChat") }}</span>
      </button>
      <button
        class="btn ghost icon-btn sidebar-toggle-btn"
        type="button"
        :title="collapsed ? t('chat.expandSessions') : t('chat.collapseSessions')"
        :aria-label="collapsed ? t('chat.expandSessions') : t('chat.collapseSessions')"
        @click="emit('toggle')"
      >
        <NavIcon :name="collapsed ? 'panel-left' : 'panel-left-close'" :size="16" />
      </button>
    </div>
    <div v-if="collapsed" class="sidebar-collapsed-actions">
      <button
        class="btn icon-btn sidebar-new-icon"
        type="button"
        :title="t('chat.newChat')"
        :aria-label="t('chat.newChat')"
        @click="compose"
      >
        <NavIcon name="plus" :size="15" />
      </button>
    </div>
    <template v-if="!collapsed">
      <input v-model="query" class="search" type="search" :aria-label="t('chat.searchPlaceholder')" :placeholder="t('chat.searchPlaceholder')" @input="onQuery" />
      <button v-if="query.trim()" type="button" class="btn compact ghost"
        @click="$router.push({ path: '/ledger', query: { tab: 'mine' }, state: { orderSearch: query.trim() } })">
        {{ t("work.stage.searchOrders") }}
      </button>
      <p v-if="error" class="error">{{ error }}</p>
      <p v-else-if="loading" class="muted">{{ t("chat.loading") }}</p>
      <ul class="session-list">
        <li v-if="!items.length && !loading" class="muted empty-hint">{{ emptyLabel }}</li>
        <li v-for="item in items" :key="item.id" :class="{ active: item.id === activeId, pinned: item.pinned }">
          <div v-if="editingId === item.id" class="rename-box">
            <input v-select-title v-model="titleDraft" class="title-edit" :aria-label="t('chat.titleAria')" @keydown.enter="!$event.isComposing && saveRename(item)" @keydown.escape="!$event.isComposing && cancelRename()" />
            <div class="rename-actions">
              <button class="btn primary compact" type="button" @click="saveRename(item)">{{ t("chat.confirm") }}</button>
              <button class="btn ghost compact" type="button" @click="cancelRename">{{ t("chat.cancel") }}</button>
            </div>
          </div>
          <template v-else>
            <button class="session-item" type="button" @click="openHit(item)">
              <strong class="session-item-title">
                <NavIcon v-if="item.pinned" name="pin" :size="12" class="pin-icon" />
                <span class="session-title-text">{{ item.title_locked ? item.title : item.work_brief?.subject || item.title }}</span>
              </strong>
              <span v-if="item.relay_pending" class="session-recovery">{{ t("work.stage.resume") }}</span>
              <span v-if="item.work_brief" class="session-business" :title="sessionBusiness(item)">
                <span class="session-status-pill" :class="item.work_brief.status === 'goal_met' ? 'archived' : item.work_brief.status === 'pending' ? 'pending' : 'active'">
                  {{ item.work_brief.status === "goal_met" ? t("files.workStatusArchived") : item.work_brief.status === "pending" ? t("ledger.statusFilter.pending") : t("files.workStatusActive") }}
                </span>
                <span>{{ (item.title_locked ? (item.work_brief.subject || item.work_brief.intent) : '') || item.work_brief.id.slice(0, 8) }}</span>
              </span>
              <span v-if="item.match || !item.work_brief" class="muted session-meta" :title="formatTimeWithZone(item.updated_at)">{{ previewOf(item) }}</span>
            </button>
            <div class="session-menu" @keydown.esc="menuId = ''">
              <button class="session-menu-btn" type="button" :aria-label="t('chat.moreActionsFor', { title: item.title })" :aria-expanded="menuId === item.id" @click.stop="toggleMenu(item.id, $event)"><NavIcon name="more" :size="15" /></button>
              <div v-if="menuId === item.id" class="chat-more-menu session-menu-list" :class="{ 'open-up': menuAbove }" role="menu">
                <button type="button" role="menuitem" @click="act(() => togglePin(item))">{{ item.pinned ? t("chat.unpin") : t("chat.pin") }}</button>
                <button type="button" role="menuitem" @click="act(() => startRename(item))">{{ t("chat.rename") }}</button>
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
.sidebar-new-btn {
  flex: 1 1 auto;
  height: 34px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
}
.sidebar-toggle-btn {
  width: 32px;
  height: 32px;
  padding: 0;
  color: var(--muted);
  flex-shrink: 0;
}
.sidebar-toggle-btn:hover {
  color: var(--ink);
}
.sidebar-collapsed-actions {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 12px 0;
  gap: 8px;
}
.sidebar-new-icon {
  width: 34px;
  height: 34px;
  padding: 0;
  border-radius: 8px;
  background: var(--card, #fff);
  border: 1px solid var(--line-strong, #d8d0c2);
  color: var(--ink);
}
.sidebar-new-icon:hover {
  background: var(--ink);
  border-color: var(--ink);
  color: #fff;
}
.session-item-title {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}
.session-title-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pin-icon {
  color: var(--brand, #8a4b12);
  flex-shrink: 0;
}
.session-item .session-recovery { color: var(--accent); font-weight: 600; font-size: 12px; }
.session-item .session-business {
  display: flex; align-items: center; gap: 6px; min-width: 0;
  color: var(--muted); margin-top: 3px; font-size: 11.5px; line-height: 1.4;
}
.session-item .session-business > span:last-child {
  min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.session-status-pill {
  flex-shrink: 0;
  font-size: 10.5px;
  font-weight: 500;
  padding: 0 5px;
  border-radius: 4px;
  line-height: 1.5;
  white-space: nowrap;
}
.session-status-pill.active {
  background: #fbf1df;
  color: #8a4b12;
}
.session-status-pill.pending {
  background: #e8f2f7;
  color: #2d5f7c;
}
.session-status-pill.archived {
  background: #e6f3eb;
  color: #207448;
}
</style>
