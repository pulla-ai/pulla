<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, provide, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import CommandPalette from "./CommandPalette.vue";
import BrandMark from "./BrandMark.vue";
import { composerDraftsKey } from "../utils/composerDrafts";
import { chatSearchKey } from "../utils/chatHistory";
import { api, clearSession, formatTime, getActor, getToken, toolTitle, type ModelSettings, type NotificationItem } from "../api";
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
  if (body === "\u5b9a\u65f6\u4efb\u52a1\u5df2\u5b8c\u6210\uff0c\u70b9\u51fb\u67e5\u770b\u7ed3\u679c") return t("notice.sysJobDoneBody");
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
});
onBeforeUnmount(() => {
  mounted = false;
  if (noticeTimer) clearInterval(noticeTimer);
  if (reconnectTimer) clearTimeout(reconnectTimer);
});

const onChat = computed(() => route.path === "/chat" || route.path.startsWith("/chat/"));
const pendingSkillReviewCount = computed(() => notifications.value.filter((n) => n.kind === "skill_review").length);
const initial = computed(() => (actor.value || "?").slice(0, 1).toUpperCase());
</script>

<template>
  <div class="app" :class="{ 'nav-open': navOpen }" @keydown.esc="navOpen = false">
    <header class="topbar">
      <button class="btn ghost menu-btn" type="button" :aria-label="t('nav.openNav')" :aria-expanded="navOpen" aria-controls="app-navigation" @click="navOpen = !navOpen">☰ {{ t("nav.menu") }}</button>
      <span class="topbar-mark"><BrandMark tone="light" :size="20" /><span>{{ t("brand.full") }}</span></span>
      <span id="mobile-chat-actions"></span>
      <button
        type="button"
        class="lang-toggle lang-toggle-light topbar-lang"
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
          <BrandMark tone="dark" :size="30" />
          <div class="mark-brand-text">
            <span>{{ t("brand.name") }}</span>
            <small v-if="locale === 'zh'">{{ t("brand.subtitle") }}</small>
          </div>
        </div>
        <button
          type="button"
          class="lang-toggle lang-toggle-dark"
          :title="locale === 'zh' ? t('lang.switchToEn') : t('lang.switchToZh')"
          :aria-label="locale === 'zh' ? t('lang.switchToEn') : t('lang.switchToZh')"
          @click="toggleLocale()"
        >
          {{ t("lang.toggleShort") }}
        </button>
      </div>
      <nav class="rail-nav">
        <div class="nav-group">{{ t("nav.personal") }}</div>
        <RouterLink class="nav" :class="{ active: onChat }" to="/chat/new">{{ t("nav.chat") }}</RouterLink>
        <RouterLink class="nav" active-class="active" to="/ledger">{{ t("nav.workOrders") }}</RouterLink>
        <RouterLink class="nav" active-class="active" to="/me/capabilities">{{ t("nav.capabilities") }}</RouterLink>
        <RouterLink class="nav" active-class="active" to="/me/jobs">{{ t("nav.jobs") }}</RouterLink>
        <RouterLink class="nav" active-class="active" to="/me/files">{{ t("nav.files") }}</RouterLink>
        <RouterLink class="nav" active-class="active" to="/me/settings">{{ t("nav.settings") }}</RouterLink>
        <button class="nav notice-nav" type="button" :class="{ active: showNotices }" @click="showNotices = !showNotices; if (showNotices) refreshNotices()">
          <span>{{ t("nav.notifications") }}</span>
          <span v-if="unreadCount" class="notice-badge">{{ unreadCount > 99 ? "99+" : unreadCount }}</span>
        </button>
        <template v-if="Object.values(modules).some(Boolean)">
          <div class="nav-group">{{ t("nav.enterprise") }}</div>
          <RouterLink v-if="modules.templates" class="nav" :class="{ active: route.path.startsWith('/admin/templates') }" to="/admin/templates">{{ t("nav.templates") }}</RouterLink>
          <RouterLink v-if="modules.connectors" class="nav" :class="{ active: route.path.startsWith('/admin/connectors') }" to="/admin/connectors">{{ t("nav.connectors") }}</RouterLink>
          <RouterLink v-if="modules.skills" class="nav notice-nav" active-class="active" to="/admin/skills">
            <span>{{ t("nav.skillsPool") }}</span>
            <span v-if="pendingSkillReviewCount" class="notice-badge">{{ pendingSkillReviewCount > 99 ? "99+" : pendingSkillReviewCount }}</span>
          </RouterLink>
          <RouterLink v-if="modules.mcp" class="nav" active-class="active" to="/admin/mcp">{{ t("nav.mcpPool") }}</RouterLink>
          <RouterLink v-if="isAdmin" class="nav" active-class="active" to="/admin/settings">{{ t("nav.enterpriseSettings") }}</RouterLink>
        </template>
      </nav>
      <div class="account">
        <div class="account-card">
          <div class="account-row">
            <span class="avatar" aria-hidden="true">{{ initial }}</span>
            <div class="account-text">
              <div class="account-head-line">
                <p class="account-name" :title="actor">{{ actor || "—" }}</p>
                <span class="account-role">{{ isAdmin ? t("role.superAdmin") : Object.values(modules).some(Boolean) ? t("role.moduleAdmin") : t("role.member") }}</span>
              </div>
              <p v-if="model" class="account-status">
                <span class="status-dot" :class="{ ok: model.configured }"></span>
                {{ model.configured ? t("account.modelReady") : t("account.modelUnconfigured") }}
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
      v-if="showNotices"
      class="drawer-mask"
      role="dialog"
      aria-modal="true"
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
            <button class="btn ghost icon-btn" type="button" :aria-label="t('notice.close')" @click="showNotices = false">✕</button>
          </div>
        </header>
        <div class="modal-body notice-drawer-body">
          <div class="notice-tools"><span>{{ t("notice.keepOriginals") }}</span><button v-if="readNoticeIds.length" class="btn ghost compact" :disabled="noticeBusy" @click="dismissNotices(readNoticeIds)">{{ t("notice.clearRead") }}</button></div>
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
                <span v-if="item.created_at" class="muted notice-card-time">{{ formatTime(item.created_at) }}</span>
              </button>
              <button class="notice-delete btn ghost icon-btn" type="button" :disabled="noticeBusy" :aria-label="t('notice.deleteAria', { title: noticeTitle(item) })" :title="t('notice.deleteTitle')" @click="dismissNotices([item.id])">✕</button>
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
