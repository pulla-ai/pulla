import { createRouter, createWebHistory } from "vue-router";
import AppShell from "./components/AppShell.vue";
import ChatPage from "./components/ChatPage.vue";
import Capabilities from "./components/Capabilities.vue";
import Jobs from "./components/Jobs.vue";
import Settings from "./components/Settings.vue";
import EnterprisePool from "./components/EnterprisePool.vue";
import TemplateList from "./components/templates/TemplateList.vue";
import TemplateStudio from "./components/templates/TemplateStudio.vue";
import Login from "./components/Login.vue";
import NotFound from "./components/NotFound.vue";
import { getToken } from "./api";
import { setPageTitleKey, type MessageKey } from "./i18n";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/login", component: Login, meta: { public: true, titleKey: "route.login" } },
    {
      path: "/",
      component: AppShell,
      children: [
        { path: "", redirect: "/chat/new" },
        { path: "ledger", component: () => import("./components/work/LedgerPage.vue"), meta: { titleKey: "route.ledger" } },
        { path: "chat", redirect: "/chat/new" },
        { path: "chat/new", component: ChatPage, meta: { titleKey: "route.chat" } },
        { path: "chat/:sessionId", component: ChatPage, props: true, meta: { titleKey: "route.chat" } },
        { path: "me/capabilities", component: Capabilities, meta: { titleKey: "route.capabilities" } },
        { path: "me/jobs", component: Jobs, meta: { titleKey: "route.jobs" } },
        { path: "me/files", component: () => import("./components/MyFiles.vue"), meta: { titleKey: "route.files" } },
        { path: "me/mcp-card/:grantId", props: true, component: () => import("./components/McpCardAuthorization.vue"), meta: { titleKey: "route.mcpCard" } },
        { path: "me/settings", component: Settings, meta: { titleKey: "route.settings" } },
        { path: "me/preferences", redirect: { path: "/me/settings", query: { tab: "appearance" } } },
        { path: "me/usage", redirect: { path: "/me/settings", query: { tab: "usage" } } },
        { path: "me/shortcuts", redirect: { path: "/me/settings", query: { tab: "shortcuts" } } },
        {
          path: "admin/skills",
          component: EnterprisePool,
          props: { initialTab: "skills" },
          meta: { admin: true, design: true, titleKey: "route.adminSkills" },
        },
        {
          path: "admin/mcp",
          component: EnterprisePool,
          props: { initialTab: "mcp" },
          meta: { admin: true, titleKey: "route.adminMcp" },
        },
        { path: "admin/templates", component: TemplateList, meta: { admin: true, design: true, titleKey: "route.adminTemplates" } },
        { path: "admin/connectors", component: () => import("./components/connectors/EnterpriseConnectors.vue"), meta: { admin: true, titleKey: "route.adminConnectors" } },
        { path: "admin/connectors/studio/:sessionId?", component: () => import("./components/connectors/ConnectorStudio.vue"), meta: { admin: true, titleKey: "connector.author.studio" } },
        { path: "admin/settings", component: () => import("./components/EnterpriseSettings.vue"), meta: { admin: true, titleKey: "route.adminSettings" } },
        {
          path: "admin/templates/:templateId",
          component: () => import("./components/templates/LampStudio.vue"),
          props: true,
          meta: { admin: true, design: true, titleKey: "route.templateStudio" },
        },
        {
          path: "admin/templates/:templateId/studio/:sessionId",
          component: () => import("./components/templates/LampStudio.vue"),
          props: true,
          meta: { admin: true, design: true, titleKey: "route.templateStudio" },
        },
        {
          path: "admin/templates/:templateId/versions",
          component: TemplateStudio,
          props: true,
          meta: { admin: true, design: true, titleKey: "route.templateVersions" },
        },
        { path: ":pathMatch(.*)*", component: NotFound, meta: { titleKey: "route.notFound" } },
      ],
    },
  ],
});

router.beforeEach((to) => {
  if (to.meta.public) {
    if (to.path === "/login" && getToken()) return "/chat/new";
    return true;
  }
  if (!getToken())
    return { path: "/login", query: to.fullPath && to.fullPath !== "/" ? { next: to.fullPath } : {} };
  return true;
});

router.afterEach((to) => {
  const key = (to.meta?.titleKey as MessageKey | undefined) || null;
  setPageTitleKey(key);
});
