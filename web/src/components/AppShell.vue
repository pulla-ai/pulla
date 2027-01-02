<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, provide, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import CommandPalette from "./CommandPalette.vue";
import ShortcutsPanel from "./ShortcutsPanel.vue";
import BrandMark from "./BrandMark.vue";
import NavIcon from "./NavIcon.vue";
import { composerDraftsKey } from "../utils/composerDrafts";
import { chatSearchKey } from "../utils/chatHistory";
import { api, clearSession, formatShortTime, formatTime, getActor, getToken, toolTitle, type ModelSettings, type NotificationItem } from "../api";
import { locale, t, toggleLocale } from "../i18n";

const route = useRoute();
const router = useRouter();
const actor = ref(getActor());
let mounted = true;
const canDesign = ref(false);
const modules = ref<Record<string, boolean>>({});
const isAdmin = ref(false);
const error = ref("");
const model = ref<ModelSettings | null>(null);
const ready = ref(false);
const notifications = ref<NotificationItem[]>([]);
const unreadCount = ref(0);
const showNotices = ref(false);
const noticeError = ref("");
const noticeBusy = ref(false);
const readNoticeIds = computed(() => notifications.value.filter((item) => item.read).map((item) => item.id));

function localizeNoticeTarget(raw: string): string {
  return raw === "\u5bf9\u8bdd" ? t("notice.defaultChatTitle") : raw;
}

function noticeTitle(item: NotificationItem): string {
  const title = item.title || "";
  if (title.startsWith("\u7b49\u5f85\u586b\u5199\u8868\u5355 \u00b7 ")) {
    return t("notice.sysFormTitle", { target: localizeNoticeTarget(title.slice(9)) });
  }
  if (title.startsWith("\u7b49\u5f85\u4f60\u7684\u9009\u62e9 \u00b7 ")) {
    return t("notice.sysQuestionTitle", { target: localizeNoticeTarget(title.slice(9)) });
  }
  if (title.startsWith("\u7b49\u5f85\u5de5\u5177\u786e\u8ba4 \u00b7 ")) {
    return t("notice.sysToolTitle", { target: localizeNoticeTarget(title.slice(9)) });
  }
  if (title.startsWith("\u5f85\u5ba1\u6280\u80fd\u6295\u7a3f \u00b7 ")) {
    return t("notice.sysSkillReviewTitle", { target: title.slice(9) });
  }
  return localizeNoticeTarget(title);
}

function noticeBody(item: NotificationItem): string {
  const body = item.body || "";
  if (body === "\u52a9\u624b\u53d1\u6765\u4e00\u4efd\u4ea4\u4e92\u8868\u5355") return t("notice.sysFormBody");
  if (body === "\u52a9\u624b\u6709\u51e0\u4e2a\u95ee\u9898\u9700\u8981\u4f60\u786e\u8ba4") return t("notice.sysQuestionBody");
  if (body === "本次运行已结束，点击查看结果" || body === "\u5b9a\u65f6\u4efb\u52a1\u5df2\u5b8c\u6210\uff0c\u70b9\u51fb\u67e5\u770b\u7ed3\u679c") return t("notice.sysJobDoneBody");
  if (body === "\u5b9a\u65f6\u4efb\u52a1\u6267\u884c\u5931\u8d25\uff0c\u70b9\u51fb\u67e5\u770b\u8be6\u60c5") return t("notice.sysJobErrorBody");
  if (body === "\u540e\u53f0\u56de\u590d\u51fa\u9519\uff0c\u70b9\u51fb\u91cd\u8bd5\u6216\u67e5\u770b") return t("notice.sysTurnErrorBody");
  const toolMatch = body.match(/^\u52a9\u624b\u8bf7\u6c42\u4f7f\u7528\u300c(.+)\u300d$/);
  if (toolMatch) return t("notice.sysToolBody", { tool: toolTitle(toolMatch[1]) });
  const skillMatch = body.match(/^(.+) \u63d0\u4ea4\u4e86\u6280\u80fd\u300c(.+)\u300d\u5f85\u7eb3\u5165\u4f01\u4e1a\u6280\u80fd\u6c60$/);
  if (skillMatch) return t("notice.sysSkillReviewBody", { actor: skillMatch[1], name: skillMatch[2] });
  return body;
}
let noticeTimer: ReturnType<typeof setInterval> | null = null;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

async function refreshNotices() {
  if (typeof document !== "undefined" && document.hidden) return;
  try {
    const res = await api.notifications();
    notifications.value = res.items || [];
    unreadCount.value = res.unread || 0;
  } catch {
    // Non-fatal background poll.
  }
}

async function openNotice(item: NotificationItem) {
  showNotices.value = false;
  if (!item.read && !item.urgent) {
    try {
      const res = await api.readNotifications([item.id]);
      notifications.value = res.items || [];
      unreadCount.value = res.unread || 0;
    } catch {
      // ignore
    }
  }
  if (!mounted || getActor() !== actor.value) return;
  if (item.kind === "archive_handoff" && item.work_kind && item.work_id && item.revision != null) {
    await router.push({ path: "/ledger", query: { kind: item.work_kind, order: item.work_id, rev: String(item.revision) } });
    return;
  }
  if (item.kind === "skill_review") {
    await router.push("/admin/skills");
    return;
  }
  if (item.session_id) {
    await router.push(item.builder_id ? `/admin/templates/${item.builder_id}/studio/${item.session_id}` : `/chat/${item.session_id}`);
  }
}

async function markAllRead() {
  try {
    const res = await api.readNotifications();
    notifications.value = res.items || [];
    unreadCount.value = res.unread || 0;
  } catch {
    // ignore
  }
}

async function dismissNotices(ids: string[]) {
  noticeBusy.value = true;
  noticeError.value = "";
  try {
    const res = await api.dismissNotifications(ids);
    notifications.value = res.items || [];
    unreadCount.value = res.unread || 0;
  } catch (err) {
    noticeError.value = err instanceof Error ? err.message : t("notice.deleteFailed");
  } finally { noticeBusy.value = false; }
}

async function refreshMe(allowRetry = true) {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  error.value = "";
  try {
    const me = await api.me();
    actor.value = me.actor;
    isAdmin.value = me.is_admin;
    canDesign.value = me.can_design_templates;
    modules.value = { templates: canDesign.value, connectors: me.can_manage_connectors, skills: me.can_manage_skills, mcp: me.can_manage_mcp, settings: isAdmin.value };
    model.value = me.model || (await api.getModel());
  } catch (item) {
    if (!mounted || getActor() !== actor.value) return;
    modules.value = {};
    isAdmin.value = false;
    canDesign.value = false;
    const status = (item as { status?: number }).status;
    if (status !== 401) {
      error.value = allowRetry ? t("account.reconnecting") : t("account.offline");
      if (allowRetry) {
        reconnectTimer = setTimeout(() => {
          void refreshMe(false);
        }, 2500);
      }
    }
  } finally {
    ready.value = true;
  }
}

async function logout() {
  const identity = getToken();
  try {
    await api.logout();
  } catch {
    // Signing out locally is enough if the server is unreachable.
  }
  if (identity !== getToken()) return;
  clearSession();
  await router.replace("/login");
}

provide(composerDraftsKey, new Map());
provide(chatSearchKey, ref(null));
provide("pulla-refresh-me", refreshMe);
provide("pulla-logout", logout);

const navOpen = ref(false);
const windowWidth = ref(typeof window !== "undefined" ? window.innerWidth : 1440);
const manualRail = ref<"expanded" | "collapsed" | null>(
  typeof localStorage !== "undefined"
    ? localStorage.getItem("pulla.railCollapsed") === "1"
      ? "collapsed"
      : localStorage.getItem("pulla.railCollapsed") === "0"
        ? "expanded"
        : null
    : null,
);
const compactRail = computed(() => {
  if (windowWidth.value <= 900) return false;
  if (manualRail.value === "collapsed") return true;
  if (manualRail.value === "expanded") return false;
  return windowWidth.value <= 1180;
});
function toggleRail() {
  const next = !compactRail.value;
  manualRail.value = next ? "collapsed" : "expanded";
  if (windowWidth.value > 1180) {
    localStorage.setItem("pulla.railCollapsed", next ? "1" : "0");
  }
}
function onResize() {
  const prev = windowWidth.value;
  windowWidth.value = window.innerWidth;
  if ((prev > 1180 && windowWidth.value <= 1180) || (prev <= 1180 && windowWidth.value > 1180)) {
    // Re-evaluate automatic breakpoint when crossing 1180px boundary unless user pinned collapsed on wide desktop.
    if (windowWidth.value <= 1180) manualRail.value = null;
    else manualRail.value = localStorage.getItem("pulla.railCollapsed") === "1" ? "collapsed" : null;
  }
}
const denied = computed(() => Boolean(route.meta.admin) && ready.value && !modules.value[route.path.split("/")[2]]);
const waitingAdmin = computed(() => Boolean(route.meta.admin) && !ready.value);

watch(
  () => route.fullPath,
  () => {
    navOpen.value = false;
    showNotices.value = false;
    void refreshNotices();
  },
);

onMounted(() => {
  void refreshMe();
  void refreshNotices();
  noticeTimer = setInterval(refreshNotices, 15000);
  window.addEventListener("resize", onResize);
  window.addEventListener("keydown", onWindowKeydown);
});
const noticeDialogEl = ref<HTMLElement | null>(null);
const shortcutDialogEl = ref<HTMLElement | null>(null);
const showShortcutHelp = ref(false);
watch(showNotices, (open) => {
  if (open) nextTick(() => noticeDialogEl.value?.focus());
});
watch(showShortcutHelp, (open) => {
  if (open) nextTick(() => shortcutDialogEl.value?.focus());
});
onBeforeUnmount(() => {
  mounted = false;
  if (noticeTimer) clearInterval(noticeTimer);
  if (reconnectTimer) clearTimeout(reconnectTimer);
  window.removeEventListener("resize", onResize);
  window.removeEventListener("keydown", onWindowKeydown);
});

function onWindowKeydown(event: KeyboardEvent) {
  if (event.key === "Escape") {
    if (showShortcutHelp.value) {
      event.stopPropagation();
      showShortcutHelp.value = false;
      return;
    }
    if (showNotices.value) {
      event.stopPropagation();
      showNotices.value = false;
    }
    return;
  }
  if (event.key === "?" && !event.ctrlKey && !event.metaKey && !event.altKey) {
    const target = event.target as HTMLElement | null;
    const tag = target?.tagName || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target?.isContentEditable) return;
    event.preventDefault();
    showShortcutHelp.value = !showShortcutHelp.value;
  }
}

const onChat = computed(() => route.path === "/chat" || route.path.startsWith("/chat/"));
const pendingSkillReviewCount = computed(() => notifications.value.filter((n) => n.kind === "skill_review").length);
const initial = computed(() => (actor.value || "?").slice(0, 1).toUpperCase());
</script>

<template>
  <div class="app" :class="{ 'nav-open': navOpen, 'rail-compact': compactRail }" @keydown.esc="navOpen = false">
    <header class="topbar">
      <button class="btn ghost menu-btn" type="button" :aria-label="t('nav.openNav')" :aria-expanded="navOpen" aria-controls="app-navigation" @click="navOpen = !navOpen">
        <NavIcon name="menu" :size="16" />
        <span>{{ t("nav.menu") }}</span>
      </button>
      <span class="topbar-mark"><BrandMark tone="dark" :size="20" /><span>{{ t("brand.full") }}</span></span>
      <span id="mobile-chat-actions"></span>
      <button
        type="button"
        class="lang-toggle lang-toggle-dark topbar-lang"
        :title="locale === 'zh' ? t('lang.switchToEn') : t('lang.switchToZh')"
        :aria-label="locale === 'zh' ? t('lang.switchToEn') : t('lang.switchToZh')"
        @click="toggleLocale()"
      >
        {{ t("lang.toggleShort") }}
      </button>
      <span class="topbar-account" :title="actor">{{ actor }}</span>
    </header>
    <button v-if="navOpen" type="button" class="rail-mask" :aria-label="t('nav.closeNav')" @click="navOpen = false"></button>
    <aside id="app-navigation" class="rail">
      <div class="mark">
        <div class="mark-brand">
          <BrandMark tone="dark" :size="24" />
          <div v-if="!compactRail" class="mark-brand-text">
            <span>{{ t("brand.name") }}</span>
            <small v-if="locale === 'zh'">{{ t("brand.subtitle") }}</small>
          </div>
        </div>
        <div v-if="!compactRail" class="mark-actions">
          <button
            type="button"
            class="lang-toggle lang-toggle-dark"
            :title="locale === 'zh' ? t('lang.switchToEn') : t('lang.switchToZh')"
            :aria-label="locale === 'zh' ? t('lang.switchToEn') : t('lang.switchToZh')"
            @click="toggleLocale()"
          >
            {{ t("lang.toggleShort") }}
          </button>
          <button
            type="button"
            class="rail-collapse-btn"
            :title="t('nav.collapseRail')"
            :aria-label="t('nav.collapseRail')"
            @click="toggleRail"
          >
            <NavIcon name="panel-left-close" :size="15" />
          </button>
        </div>
      </div>
      <div v-if="compactRail" class="rail-expand-row">
        <button
          type="button"
          class="rail-collapse-btn"
          :title="t('nav.expandRail')"
          :aria-label="t('nav.expandRail')"
          @click="toggleRail"
        >
          <NavIcon name="panel-left" :size="15" />
        </button>
      </div>
      <nav class="rail-nav">
        <div class="nav-section">
          <div class="nav-group">{{ t("nav.personal") }}</div>
          <RouterLink class="nav" :class="{ active: onChat }" to="/chat/new" :data-tip="t('nav.chat')" :title="compactRail ? t('nav.chat') : undefined">
            <NavIcon name="chat" /><span class="nav-text">{{ t("nav.chat") }}</span>
          </RouterLink>
          <RouterLink class="nav" active-class="active" to="/ledger" :data-tip="t('nav.workOrders')" :title="compactRail ? t('nav.workOrders') : undefined">
            <NavIcon name="orders" /><span class="nav-text">{{ t("nav.workOrders") }}</span>
          </RouterLink>
          <RouterLink class="nav" active-class="active" to="/me/capabilities" :data-tip="t('nav.capabilities')" :title="compactRail ? t('nav.capabilities') : undefined">
            <NavIcon name="capabilities" /><span class="nav-text">{{ t("nav.capabilities") }}</span>
          </RouterLink>
          <RouterLink class="nav" active-class="active" to="/me/jobs" :data-tip="t('nav.jobs')" :title="compactRail ? t('nav.jobs') : undefined">
            <NavIcon name="jobs" /><span class="nav-text">{{ t("nav.jobs") }}</span>
          </RouterLink>
          <RouterLink class="nav" active-class="active" to="/me/files" :data-tip="t('nav.files')" :title="compactRail ? t('nav.files') : undefined">
            <NavIcon name="files" /><span class="nav-text">{{ t("nav.files") }}</span>
          </RouterLink>
          <RouterLink class="nav" active-class="active" to="/me/settings" :data-tip="t('nav.settings')" :title="compactRail ? t('nav.settings') : undefined">
            <NavIcon name="settings" /><span class="nav-text">{{ t("nav.settings") }}</span>
          </RouterLink>
          <button
            class="nav notice-nav"
            type="button"
            :class="{ active: showNotices, 'has-badge': unreadCount > 0 }"
            :data-tip="t('nav.notifications')"
            :title="compactRail ? t('nav.notifications') : undefined"
            @click="showNotices = !showNotices; if (showNotices) refreshNotices()"
          >
            <span class="nav-label-group"><NavIcon name="notifications" /><span class="nav-text">{{ t("nav.notifications") }}</span></span>
            <span v-if="unreadCount" class="notice-badge">{{ unreadCount > 99 ? "99+" : unreadCount }}</span>
          </button>
        </div>
        <div v-if="Object.values(modules).some(Boolean)" class="nav-section">
          <div class="nav-group">{{ t("nav.enterprise") }}</div>
          <RouterLink v-if="modules.templates" class="nav" :class="{ active: route.path.startsWith('/admin/templates') }" to="/admin/templates" :data-tip="t('nav.templates')" :title="compactRail ? t('nav.templates') : undefined">
            <NavIcon name="templates" /><span class="nav-text">{{ t("nav.templates") }}</span>
          </RouterLink>
          <RouterLink v-if="modules.connectors" class="nav" :class="{ active: route.path.startsWith('/admin/connectors') }" to="/admin/connectors" :data-tip="t('nav.connectors')" :title="compactRail ? t('nav.connectors') : undefined">
            <NavIcon name="connectors" /><span class="nav-text">{{ t("nav.connectors") }}</span>
          </RouterLink>
          <RouterLink
            v-if="modules.skills"
            class="nav notice-nav"
            :class="{ 'has-badge': pendingSkillReviewCount > 0 }"
            active-class="active"
            to="/admin/skills"
            :data-tip="t('nav.skillsPool')"
            :title="compactRail ? t('nav.skillsPool') : undefined"
          >
            <span class="nav-label-group"><NavIcon name="skills" /><span class="nav-text">{{ t("nav.skillsPool") }}</span></span>
            <span v-if="pendingSkillReviewCount" class="notice-badge">{{ pendingSkillReviewCount > 99 ? "99+" : pendingSkillReviewCount }}</span>
          </RouterLink>
          <RouterLink v-if="modules.mcp" class="nav" active-class="active" to="/admin/mcp" :data-tip="t('nav.mcpPool')" :title="compactRail ? t('nav.mcpPool') : undefined">
            <NavIcon name="mcp" /><span class="nav-text">{{ t("nav.mcpPool") }}</span>
          </RouterLink>
          <RouterLink v-if="isAdmin" class="nav" active-class="active" to="/admin/settings" :data-tip="t('nav.enterpriseSettings')" :title="compactRail ? t('nav.enterpriseSettings') : undefined">
            <NavIcon name="enterprise" /><span class="nav-text">{{ t("nav.enterpriseSettings") }}</span>
          </RouterLink>
        </div>
      </nav>
      <div class="account">
        <div v-if="compactRail" class="account-compact">
          <button
            type="button"
            class="lang-toggle lang-toggle-dark compact-lang"
            :title="locale === 'zh' ? t('lang.switchToEn') : t('lang.switchToZh')"
            :aria-label="locale === 'zh' ? t('lang.switchToEn') : t('lang.switchToZh')"
            @click="toggleLocale()"
          >
            {{ t("lang.toggleShort") }}
          </button>
          <RouterLink
            to="/me/settings"
            class="avatar compact-avatar"
            :title="`${actor || '—'} · ${model?.configured ? t('account.modelReady') : t('account.modelUnconfigured')}`"
          >
            <span>{{ initial }}</span>
            <i v-if="model" class="compact-status-dot" :class="{ ok: model.configured }" />
          </RouterLink>
          <button
            class="rail-collapse-btn"
            type="button"
            :title="t('account.signOut')"
            :aria-label="t('account.signOut')"
            @click="logout"
          >
            <NavIcon name="logout" :size="15" />
          </button>
        </div>
        <div v-else class="account-card">
          <div class="account-row">
            <span class="avatar" aria-hidden="true">{{ initial }}</span>
            <div class="account-text">
              <div class="account-head-line">
                <p class="account-name" :title="actor">{{ actor || "—" }}</p>
                <span class="account-role">{{ isAdmin ? t("role.superAdmin") : Object.values(modules).some(Boolean) ? t("role.moduleAdmin") : t("role.member") }}</span>
              </div>
              <p v-if="model" class="account-status">
                <span class="account-status-mark" :class="{ ok: model.configured }" aria-hidden="true">{{ model.configured ? "✓" : "○" }}</span>
                <span>{{ model.configured ? t("account.modelReady") : t("account.modelUnconfigured") }}</span>
              </p>
            </div>
          </div>
          <p v-if="error" class="error">{{ error }}</p>
          <button class="rail-logout-btn" type="button" @click="logout">{{ t("account.signOut") }}</button>
        </div>
      </div>
    </aside>
    <CommandPalette :modules="modules" />
    <div
      v-if="showShortcutHelp"
      ref="shortcutDialogEl"
      class="drawer-mask"
      role="dialog"
      aria-modal="true"
      aria-label="Shortcuts"
      tabindex="-1"
      @click.self="showShortcutHelp = false"
    >
      <section class="modal-card shortcut-help-card" style="max-width: 680px; margin: 6vh auto; padding: 18px; background: var(--panel, #fff); border-radius: 12px;">
        <header class="modal-head">
          <h3 class="modal-title">{{ locale === 'zh' ? '快捷键说明' : 'Keyboard shortcuts' }}</h3>
          <button class="btn ghost icon-btn" type="button" :aria-label="t('notice.close')" @click="showShortcutHelp = false"><NavIcon name="close" :size="15" /></button>
        </header>
        <ShortcutsPanel />
      </section>
    </div>
    <div
      v-if="showNotices"
      ref="noticeDialogEl"
      class="drawer-mask"
      role="dialog"
      aria-modal="true"
      tabindex="-1"
      :aria-label="t('notice.dialogLabel')"
      @click.self="showNotices = false"
      @keydown.escape="showNotices = false"
    >
      <aside class="drawer-panel notice-drawer">
        <header class="modal-head">
          <div style="display: flex; align-items: center; gap: 8px">
            <h3 class="modal-title">{{ t("notice.title") }}</h3>
            <span v-if="unreadCount" class="pill published">{{ t("notice.unread", { count: unreadCount }) }}</span>
          </div>
          <div style="display: flex; align-items: center; gap: 6px">
            <button v-if="unreadCount" class="btn ghost compact" type="button" @click="markAllRead">{{ t("notice.markAllRead") }}</button>
            <button class="btn ghost icon-btn" type="button" :aria-label="t('notice.close')" @click="showNotices = false"><NavIcon name="close" :size="15" /></button>
          </div>
        </header>
        <div class="modal-body notice-drawer-body">
          <div v-if="readNoticeIds.length" class="notice-tools">
            <button class="btn ghost compact" style="margin-left: auto" :disabled="noticeBusy" :title="t('notice.keepOriginals')" @click="dismissNotices(readNoticeIds)">{{ t("notice.clearRead") }}</button>
          </div>
          <p v-if="noticeError" class="error" role="alert">{{ noticeError }}</p>
          <div v-if="!notifications.length" class="card-block empty-card">
            <strong>{{ t("notice.emptyTitle") }}</strong>
            <p class="hint">{{ t("notice.emptyHint") }}</p>
          </div>
          <ul v-else class="notice-drawer-list">
            <li v-for="item in notifications" :key="item.id" class="notice-card" :class="{ unread: !item.read, urgent: item.urgent }">
              <button type="button" class="notice-card-btn" @click="openNotice(item)">
                <div class="notice-card-top">
                  <span v-if="!item.read" class="notice-dot" :class="{ urgent: item.urgent }" />
                  <strong>{{ noticeTitle(item) }}</strong>
                </div>
                <p class="notice-card-body">{{ noticeBody(item) }}</p>
                <span v-if="item.created_at" class="muted notice-card-time" :title="formatTime(item.created_at)">{{ formatShortTime(item.created_at) }}</span>
              </button>
              <button class="notice-delete btn ghost icon-btn" type="button" :disabled="noticeBusy" :aria-label="t('notice.deleteAria', { title: noticeTitle(item) })" :title="t('notice.deleteTitle')" @click="dismissNotices([item.id])"><NavIcon name="close" :size="13" /></button>
            </li>
          </ul>
        </div>
      </aside>
    </div>
    <div class="stage">
      <section v-if="denied" class="page">
        <h1 class="page-title">{{ t("shell.noAccessTitle") }}</h1>
        <p class="muted">{{ t("shell.noAccessDesc") }}</p>
        <RouterLink class="btn" to="/chat/new">{{ t("shell.backToChat") }}</RouterLink>
      </section>
      <div v-else-if="waitingAdmin" class="empty">{{ t("shell.loading") }}</div>
      <router-view v-else v-slot="{ Component }">
        <component :is="Component" v-on="route.path.endsWith('/settings') ? { actorChange: refreshMe, modelChange: refreshMe } : {}" />
      </router-view>
    </div>
  </div>
</template>
