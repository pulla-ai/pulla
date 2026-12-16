<script setup lang="ts">
import { computed, inject, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { chatSearchKey } from "../utils/chatHistory";
import { useRouter } from "vue-router";
import { api, type ChatSessionSummary } from "../api";
import { t } from "../i18n";

const props = defineProps<{ modules: Record<string, boolean> }>();
const router = useRouter();
const open = ref(false);
const query = ref("");
const index = ref(0);
const searchHit = inject(chatSearchKey, ref(null));
const sessions = ref<ChatSessionSummary[]>([]);
const input = ref<HTMLInputElement | null>(null);
let timer: ReturnType<typeof setTimeout> | null = null;

type Item = { key: string; label: string; hint: string; go: () => void };

const pages = computed<Item[]>(() => {
  const list: [string, string, string][] = [
    [t("palette.newChat"), "/chat/new", t("palette.newChatHint")],
    [t("palette.capabilities"), "/me/capabilities", t("palette.capabilitiesHint")],
    [t("palette.jobs"), "/me/jobs", t("palette.jobsHint")],
    [t("palette.files"), "/me/files", t("palette.filesHint")],
    [t("palette.settingsAccount"), "/me/settings", t("palette.settingsAccountHint")],
    [t("palette.settingsTools"), "/me/settings?tab=tools", t("palette.settingsToolsHint")],
    [t("palette.settingsAppearance"), "/me/settings?tab=appearance", t("palette.settingsAppearanceHint")],
    [t("palette.settingsModel"), "/me/settings?tab=model", t("palette.settingsModelHint")],
    [t("palette.settingsCloud"), "/me/settings?tab=cloud", t("palette.settingsCloudHint")],
    [t("palette.settingsUsage"), "/me/settings?tab=usage", t("palette.settingsUsageHint")],
    [t("palette.settingsShortcuts"), "/me/settings?tab=shortcuts", t("palette.settingsShortcutsHint")],
  ];
  if (props.modules.templates) list.push([t("palette.adminTemplates"), "/admin/templates", t("palette.adminTemplatesHint")]);
  if (props.modules.connectors) list.push([t("palette.adminConnectors"), "/admin/connectors", t("palette.adminConnectorsHint")]);
  if (props.modules.skills) list.push([t("palette.adminSkills"), "/admin/skills", t("palette.adminSkillsHint")]);
  if (props.modules.mcp) list.push([t("palette.adminMcp"), "/admin/mcp", t("palette.adminMcpHint")]);
  if (props.modules.settings) {
    list.push(
      [t("palette.adminMembers"), "/admin/settings", t("palette.adminMembersHint")],
      [t("palette.adminGroups"), "/admin/settings?tab=groups", t("palette.adminGroupsHint")],
      [t("palette.adminModel"), "/admin/settings?tab=model", t("palette.adminModelHint")],
    );
  }
  return list.map(([label, path, hint]) => ({ key: `page:${path}`, label, hint, go: () => router.push(path) }));
});

const items = computed<Item[]>(() => {
  const q = query.value.trim().toLowerCase();
  const pageHits = pages.value.filter((item) => !q || item.label.toLowerCase().includes(q) || item.hint.toLowerCase().includes(q));
  const chatHits = sessions.value.slice(0, 8).map((row) => ({
    key: `chat:${row.id}`,
    label: row.title || t("palette.untitledChat"),
    hint: row.match || t("palette.chatHint"),
    go: () => {
      searchHit.value = q && row.match ? { id: row.id, q: query.value.trim() } : null;
      router.push(`/chat/${row.id}`);
    },
  }));
  return [...pageHits, ...chatHits];
});

async function searchSessions() {
  try {
    sessions.value = (await api.listSessions(query.value.trim())).sessions.filter((row) => !row.archived);
  } catch {
    sessions.value = [];
  }
}

watch(query, () => {
  index.value = 0;
  if (timer) clearTimeout(timer);
  timer = setTimeout(searchSessions, 150);
});

function show() {
  open.value = true;
  query.value = "";
  index.value = 0;
  void searchSessions();
  nextTick(() => input.value?.focus());
}

function close() {
  open.value = false;
}

function pick(item?: Item) {
  if (!item) return;
  close();
  item.go();
}

function onKey(event: KeyboardEvent) {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    if (open.value) close();
    else show();
    return;
  }
  if (!open.value) return;
  if (event.key === "Escape") {
    event.preventDefault();
    close();
  } else if (event.key === "ArrowDown") {
    event.preventDefault();
    index.value = (index.value + 1) % Math.max(items.value.length, 1);
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    index.value = (index.value - 1 + items.value.length) % Math.max(items.value.length, 1);
  } else if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    pick(items.value[index.value]);
  }
}

onMounted(() => window.addEventListener("keydown", onKey));
onUnmounted(() => {
  window.removeEventListener("keydown", onKey);
  if (timer) clearTimeout(timer);
});
defineExpose({ show });
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="palette-mask" @click.self="close">
      <div class="palette" role="dialog" :aria-label="t('palette.dialogLabel')">
        <input ref="input" v-model="query" class="palette-input" :placeholder="t('palette.searchPlaceholder')" :aria-label="t('palette.searchLabel')" />
        <ul class="palette-list" role="listbox">
          <li v-if="!items.length" class="palette-empty">{{ t("palette.noResults") }}</li>
          <li
            v-for="(item, i) in items"
            :key="item.key"
            role="option"
            :aria-selected="i === index"
            :class="{ active: i === index }"
            @mouseenter="index = i"
            @mousedown.prevent="pick(item)"
          >
            <strong>{{ item.label }}</strong>
            <span class="muted">{{ item.hint }}</span>
          </li>
        </ul>
        <p class="palette-foot muted">{{ t("palette.footerHint") }}</p>
      </div>
    </div>
  </Teleport>
</template>
