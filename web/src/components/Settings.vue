<script setup lang="ts">
import { computed, defineAsyncComponent, inject, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, getTimezone, getTimezones, setSession, setTimezone, toolTitle, type BuiltInTool, type CommandAllow } from "../api";
import { t, type MessageKey } from "../i18n";
import ModelPresets from "./ModelPresets.vue";
import CloudComputer from "./CloudComputer.vue";
import Preferences from "./Preferences.vue";
import UsagePanel from "./UsagePanel.vue";
import ShortcutsPanel from "./ShortcutsPanel.vue";

import McpAccessPanel from "./McpAccessPanel.vue";

const TOOL_GROUP_KEYS: Record<string, MessageKey> = {
  "\u6587\u4ef6": "settings.toolGroup.file",
  "\u4ea4\u4e92": "settings.toolGroup.interaction",
  "\u547d\u4ee4": "settings.toolGroup.command",
  "\u4efb\u52a1": "settings.toolGroup.task",
  "\u6280\u80fd": "settings.toolGroup.skill",
  "\u6d4f\u89c8\u5668": "settings.toolGroup.browser",
  "\u8054\u7f51": "settings.toolGroup.web",
};

const BUILTIN_TOOL_KEYS: Record<string, { title: MessageKey; blurb: MessageKey }> = {
  Read: { title: "settings.tool.Read.title", blurb: "settings.tool.Read.blurb" },
  Write: { title: "settings.tool.Write.title", blurb: "settings.tool.Write.blurb" },
  Edit: { title: "settings.tool.Edit.title", blurb: "settings.tool.Edit.blurb" },
  Glob: { title: "settings.tool.Glob.title", blurb: "settings.tool.Glob.blurb" },
  Grep: { title: "settings.tool.Grep.title", blurb: "settings.tool.Grep.blurb" },
  LS: { title: "settings.tool.LS.title", blurb: "settings.tool.LS.blurb" },
  RequestFileAccess: { title: "settings.tool.RequestFileAccess.title", blurb: "settings.tool.RequestFileAccess.blurb" },
  InspectGrantedFiles: { title: "settings.tool.InspectGrantedFiles.title", blurb: "settings.tool.InspectGrantedFiles.blurb" },
  CopyGrantedFile: { title: "settings.tool.CopyGrantedFile.title", blurb: "settings.tool.CopyGrantedFile.blurb" },
  RequestUserInteraction: { title: "settings.tool.RequestUserInteraction.title", blurb: "settings.tool.RequestUserInteraction.blurb" },
  Bash: { title: "settings.tool.Bash.title", blurb: "settings.tool.Bash.blurb" },
  BashOutput: { title: "settings.tool.BashOutput.title", blurb: "settings.tool.BashOutput.blurb" },
  KillShell: { title: "settings.tool.KillShell.title", blurb: "settings.tool.KillShell.blurb" },
  Agent: { title: "settings.tool.Agent.title", blurb: "settings.tool.Agent.blurb" },
  ListSkills: { title: "settings.tool.ListSkills.title", blurb: "settings.tool.ListSkills.blurb" },
  ReadSkill: { title: "settings.tool.ReadSkill.title", blurb: "settings.tool.ReadSkill.blurb" },
  CheckoutPersonalSkill: { title: "settings.tool.CheckoutPersonalSkill.title", blurb: "settings.tool.CheckoutPersonalSkill.blurb" },
  SavePersonalSkill: { title: "settings.tool.SavePersonalSkill.title", blurb: "settings.tool.SavePersonalSkill.blurb" },
  Browser: { title: "settings.tool.Browser.title", blurb: "settings.tool.Browser.blurb" },
  SearchWeb: { title: "settings.tool.SearchWeb.title", blurb: "settings.tool.SearchWeb.blurb" },
  FetchWeb: { title: "settings.tool.FetchWeb.title", blurb: "settings.tool.FetchWeb.blurb" },
};

function toolGroupLabel(group: string): string {
  const key = TOOL_GROUP_KEYS[group];
  return key ? t(key) : group;
}

function localizedToolTitle(item: BuiltInTool): string {
  const entry = BUILTIN_TOOL_KEYS[item.id];
  return entry ? t(entry.title) : item.title;
}

function localizedToolBlurb(item: BuiltInTool): string {
  const entry = BUILTIN_TOOL_KEYS[item.id];
  return entry ? t(entry.blurb) : item.blurb;
}

const PersonalCredentials = defineAsyncComponent(() => import("./PersonalCredentials.vue"));
const supportsCredentials = ref(false);
const TAB_IDS = [
  "account",
  "credentials",
  "mcp_access",
  "appearance",
  "cloud",
  "shortcuts",
  "model",
  "tools",
  "usage",
] as const;
type TabId = (typeof TAB_IDS)[number];
const tabs = computed<{ id: TabId; label: string }[]>(() => [
  { id: "account", label: t("settings.tabAccount") },
  { id: "credentials", label: t("settings.tabCredentials") },
  { id: "mcp_access", label: t("settings.tabMcpAccess") },
  { id: "appearance", label: t("settings.tabAppearance") },
  { id: "cloud", label: t("settings.tabCloud") },
  { id: "shortcuts", label: t("settings.tabShortcuts") },
  { id: "model", label: t("settings.tabModel") },
  { id: "tools", label: t("settings.tabTools") },
  { id: "usage", label: t("settings.tabUsage") },
]);
const visibleTabs = computed(() => tabs.value.filter(item => item.id !== "credentials" || supportsCredentials.value));
const route = useRoute();
const router = useRouter();
const tab = computed<TabId>(() => {
  const value = route.query.tab === "models" ? "model" : String(route.query.tab || "account");
  return (visibleTabs.value.some((item) => item.id === value) ? value : "account") as TabId;
});
function pickTab(id: TabId) {
  router.replace({ path: "/me/settings", query: id === "account" ? {} : { tab: id } });
}

const emit = defineEmits<{ actorChange: []; modelChange: [] }>();
const logout = inject<() => Promise<void>>("pulla-logout");

const actor = ref("");
const isAdmin = ref(false);
const hasManagement = ref(false);
const error = ref("");
const savedHint = ref("");
const timezone = ref(getTimezone());
const showPassword = ref(false);
const passwordForm = ref({ current: "", next: "", again: "" });
const passwordHint = ref("");

async function load() {
  error.value = "";
  try {
    const me = await api.me();
    actor.value = me.actor;
    isAdmin.value = me.is_admin;
    supportsCredentials.value = "personal_connector_credentials" in me && me.personal_connector_credentials === true;
    hasManagement.value = me.roles.length > 0;
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("settings.errConnect");
  }
}

function saveTimezone() {
  setTimezone(timezone.value);
  savedHint.value = t("settings.timezoneSaved");
}

function onModelChanged() {
  emit("modelChange");
}

async function changePassword() {
  passwordHint.value = "";
  if (passwordForm.value.next !== passwordForm.value.again) {
    passwordHint.value = t("settings.passwordMismatch");
    return;
  }
  try {
    const result = await api.changePassword(passwordForm.value.current, passwordForm.value.next);
    setSession(result.token, actor.value);
    passwordForm.value = { current: "", next: "", again: "" };
    showPassword.value = false;
    passwordHint.value = t("settings.passwordUpdated");
  } catch (item) {
    passwordHint.value = item instanceof Error ? item.message : t("settings.errChangePassword");
  }
}

const commandAllows = ref<CommandAllow[]>([]);
const builtInTools = ref<BuiltInTool[]>([]);
const toolHint = ref("");

const toolGroups = computed(() => {
  const groups = new Map<string, BuiltInTool[]>();
  for (const item of builtInTools.value) {
    const key = item.group || t("settings.toolsOtherGroup");
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(item);
  }
  return Array.from(groups.entries());
});

async function loadTools() {
  try {
    builtInTools.value = (await api.getTools()).tools;
  } catch {
    builtInTools.value = [];
  }
}

async function changeToolPolicy(toolId: string, policy: string) {
  toolHint.value = "";
  error.value = "";
  try {
    builtInTools.value = (await api.saveTools({ [toolId]: policy })).tools;
    toolHint.value = t("settings.toolsUpdated");
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("settings.errSaveTools");
  }
}

async function loadAllows() {
  try {
    commandAllows.value = (await api.getCommandAllows()).allows;
  } catch {
    commandAllows.value = [];
  }
}
async function revokeAllow(item: CommandAllow) {
  try {
    commandAllows.value = (await api.deleteCommandAllow(item.id)).allows;
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("settings.errRevoke");
  }
}

onMounted(() => {
  load();
  loadTools();
  loadAllows();
});
</script>

<template>
  <section class="page page-narrow settings-page">
    <header class="page-head">
      <div>
        <h1 class="page-title">{{ t("settings.title") }}</h1>
        <p class="page-sub">{{ t("settings.subtitle") }}</p>
      </div>
    </header>
    <div class="settings-layout">
    <nav class="settings-nav" :aria-label="t('settings.navAria')">
      <template v-for="item in visibleTabs" :key="item.id">
      <span v-if="item.id === 'model'" class="settings-advanced-label">{{ t("settings.advanced") }}</span>
      <button
        type="button"
        class="settings-nav-item"
        :class="{ active: tab === item.id }"
        :aria-current="tab === item.id ? 'page' : undefined"
        @click="pickTab(item.id)"
      >{{ item.label }}</button>
      </template>
    </nav>
    <div class="settings-content">
    <p v-if="error" class="error">{{ error }}</p>

    <PersonalCredentials v-if="tab === 'credentials'" />
    <McpAccessPanel v-if="tab === 'mcp_access'" :can-manage="hasManagement" />
    <div v-show="tab === 'account'" class="settings-tab">

    <section class="card-block">
      <div class="card-head">
        <div>
          <h2 class="card-title">{{ t("settings.accountTitle") }}</h2>
          <p class="hint">{{ isAdmin ? t("settings.signedInAsAdmin", { actor }) : t("settings.signedInAs", { actor }) }}</p>
        </div>
        <div class="card-actions">
          <button class="btn" type="button" @click="showPassword = !showPassword">{{ showPassword ? t("settings.cancel") : t("settings.changePassword") }}</button>
          <button class="btn danger" type="button" @click="logout?.()">{{ t("settings.signOut") }}</button>
        </div>
      </div>
      <form v-if="showPassword" class="form-grid" @submit.prevent="changePassword">
        <label class="field">{{ t("settings.currentPassword") }}<input v-model="passwordForm.current" type="password" autocomplete="current-password" /></label>
        <span />
        <label class="field">{{ t("settings.newPassword") }}<input v-model="passwordForm.next" type="password" autocomplete="new-password" :placeholder="t('settings.newPasswordPlaceholder')" /></label>
        <label class="field">{{ t("settings.confirmPassword") }}<input v-model="passwordForm.again" type="password" autocomplete="new-password" /></label>
        <div class="form-actions"><button class="btn primary" type="submit">{{ t("settings.saveNewPassword") }}</button></div>
      </form>
      <p v-if="passwordHint" class="hint ok-hint">{{ passwordHint }}</p>
    </section>

    <section class="card-block">
      <h2 class="card-title">{{ t("settings.timezoneTitle") }}</h2>
      <p class="hint">{{ t("settings.timezoneHint") }}</p>
      <label class="field field-inline">
        {{ t("settings.timezoneLabel") }}
        <select v-model="timezone" @change="saveTimezone">
          <option v-for="item in getTimezones()" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
      </label>
      <p v-if="savedHint" class="hint ok-hint">{{ savedHint }}</p>
    </section>

    </div>

    <div v-if="tab === 'model'" class="settings-tab">
      <ModelPresets @changed="onModelChanged" />
    </div>

    <div v-if="tab === 'cloud'" class="settings-tab">
      <CloudComputer />
    </div>

    <Preferences v-if="tab === 'appearance'" embedded />
    <UsagePanel v-if="tab === 'usage'" />
    <ShortcutsPanel v-if="tab === 'shortcuts'" />

    <div v-if="tab === 'tools'" class="settings-tab">
      <p class="hint">{{ t("settings.toolsLead") }}</p>
      <section class="card-block">
        <h2 class="card-title">{{ t("settings.builtInToolsTitle") }}</h2>
        <p class="hint">{{ t("settings.builtInToolsHint") }}</p>
        <p v-if="toolHint" class="hint ok-hint">{{ toolHint }}</p>
        <div v-for="[group, list] in toolGroups" :key="group" class="tool-group">
          <h3 class="tool-group-title">{{ toolGroupLabel(group) }}</h3>
          <ul class="plain-list">
            <li v-for="item in list" :key="item.id" class="tool-policy-row">
              <div>
                <strong>{{ localizedToolTitle(item) }}</strong>
                <div class="muted">{{ localizedToolBlurb(item) }}</div>
              </div>
              <select
                :value="item.policy"
                :aria-label="t('settings.toolPolicyAria', { title: localizedToolTitle(item) })"
                @change="changeToolPolicy(item.id, ($event.target as HTMLSelectElement).value)"
              >
                <option value="allow">{{ t("settings.toolAllow") }}</option>
                <option value="confirm">{{ t("settings.toolConfirm") }}</option>
                <option value="deny">{{ t("settings.toolDeny") }}</option>
              </select>
            </li>
          </ul>
        </div>
      </section>

      <section class="card-block">
        <h2 class="card-title">{{ t("settings.allowedCommandsTitle") }}</h2>
        <p class="hint">{{ t("settings.allowedCommandsHint") }}</p>
        <p v-if="!commandAllows.length" class="muted">{{ t("settings.allowedCommandsEmpty") }}</p>
        <ul v-else class="plain-list">
          <li v-for="item in commandAllows" :key="item.id" class="allow-row">
            <span class="allow-text">{{ t("settings.commandStartsWith") }} <code>{{ item.pattern }}</code><span class="muted"> · {{ toolTitle(item.tool) }}</span></span>
            <button class="btn ghost danger compact" type="button" @click="revokeAllow(item)">{{ t("settings.revoke") }}</button>
          </li>
        </ul>
      </section>
    </div>

    </div>
    </div>
  </section>
</template>

<style scoped>
.settings-advanced-label { display: block; border-top: 1px solid var(--line); margin-top: 12px; padding: 16px 12px 6px; color: var(--muted); font-size: 12px; }
@media(max-width:900px) { .settings-advanced-label { display: none; } }
</style>
