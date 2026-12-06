<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { formatTime, getActor, request } from "../api";
import { t } from "../i18n";
import ConfirmButton from "./ConfirmButton.vue";
import McpCredentialConfig from "./McpCredentialConfig.vue";

defineProps<{ canManage: boolean }>();

type Credential = {
  id: string;
  label: string;
  prefix: string;
  allow_admin: boolean;
  expires_at: string | null;
  last_used_at: string | null;
  last_client: string;
};

const rows = ref<Credential[]>([]);
const selected = ref("");
const label = ref("");
const days = ref<number | null>(90);
const allowAdmin = ref(false);
const saving = ref(false);
const revoking = ref("");
const refreshNote = ref("");
const refreshing = ref(false);
const loaded = ref(false);
const error = ref("");
const now = ref(Date.now());
const preference = "pulla.mcp.config." + getActor();
let listRequest = 0;
let timer: ReturnType<typeof setInterval>;

function expired(row: Credential) {
  return !!row.expires_at && Date.parse(row.expires_at) <= now.value;
}

function select(id: string) {
  selected.value = id;
  if (id) sessionStorage.setItem(preference, id);
  else sessionStorage.removeItem(preference);
}

async function load(preferred?: string, manual = false) {
  if (manual || preferred) refreshNote.value = "";
  const turn = ++listRequest;
  refreshing.value = true;
  try {
    const { tokens } = await request<{ tokens: Credential[] }>("/api/me/tokens");
    if (turn !== listRequest) return;
    now.value = Date.now();
    const available = tokens.filter(row => !expired(row));
    const keep = preferred || selected.value || sessionStorage.getItem(preference);
    if (preferred || !loaded.value || (selected.value && !available.some(row => row.id === selected.value))) {
      select(available.find(row => row.id === keep)?.id || available[0]?.id || "");
    }
    rows.value = tokens;
    if (manual) refreshNote.value = tokens.length ? t("mcpAccess.refreshed") : t("mcpAccess.refreshedEmpty");
    loaded.value = true;
    error.value = "";
  } catch (e) {
    if (turn === listRequest) error.value = e instanceof Error ? e.message : t("mcpAccess.errLoad");
  } finally {
    if (turn === listRequest) refreshing.value = false;
  }
}

async function generate() {
  if (saving.value) return;
  saving.value = true;
  error.value = "";
  try {
    const created = await request<{ id: string }>("/api/me/tokens", {
      method: "POST",
      body: JSON.stringify({ label: label.value.trim(), expires_days: days.value, allow_admin: allowAdmin.value }),
    });
    label.value = "";
    allowAdmin.value = false;
    await load(created.id);
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("mcpAccess.errGenerate");
  } finally {
    saving.value = false;
  }
}

async function revoke(id: string) {
  refreshNote.value = "";
  revoking.value = id;
  try {
    await request("/api/me/tokens/" + encodeURIComponent(id), { method: "DELETE" });
    rows.value = rows.value.filter(row => row.id !== id);
    if (selected.value === id) select(rows.value.find(row => !expired(row))?.id || "");
    await load();
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("mcpAccess.errRevoke");
  } finally {
    revoking.value = "";
  }
}

function refreshVisible() {
  if (document.visibilityState === "visible" && !refreshing.value && !saving.value && !revoking.value) void load();
}

onMounted(() => {
  void load();
  timer = setInterval(refreshVisible, 15000);
  document.addEventListener("visibilitychange", refreshVisible);
});
onBeforeUnmount(() => {
  listRequest++;
  clearInterval(timer);
  document.removeEventListener("visibilitychange", refreshVisible);
});
</script>

<template>
  <div class="settings-tab access-panel">
    <section class="card-block">
      <h2 class="card-title">{{ t("mcpAccess.title") }}</h2>
      <p class="hint">{{ t("mcpAccess.subtitle") }}</p>
      <form class="access-form" @submit.prevent="generate">
        <div class="form-fields">
          <label class="field">{{ t("mcpAccess.labelField") }}
            <input v-model="label" maxlength="120" :placeholder="t('mcpAccess.labelPlaceholder')" />
          </label>
          <label class="field">{{ t("mcpAccess.expiryField") }}
            <select v-model="days">
              <option :value="90">{{ t("mcpAccess.days90") }}</option>
              <option :value="30">{{ t("mcpAccess.days30") }}</option>
              <option :value="null">{{ t("mcpAccess.neverExpires") }}</option>
            </select>
          </label>
        </div>
        <div class="form-footer">
          <div v-if="canManage" class="scope-option">
            <label><input v-model="allowAdmin" type="checkbox" />{{ t("mcpAccess.allowAdmin") }}</label>
            <p v-if="allowAdmin" class="hint">{{ t("mcpAccess.allowAdminHint") }}</p>
          </div>
          <button type="submit" class="btn primary" :disabled="saving">{{ saving ? t("mcpAccess.generating") : t("mcpAccess.generate") }}</button>
        </div>
      </form>
    </section>

    <section class="card-block" aria-labelledby="mcp-credentials-title">
      <header class="card-head">
        <h2 id="mcp-credentials-title" class="card-title">{{ t("mcpAccess.credentialsTitle") }}</h2>
        <button type="button" class="btn compact" :disabled="refreshing || saving || !!revoking" @click="load(undefined, true)">
          {{ refreshing ? t("mcpAccess.refreshing") : t("mcpAccess.refreshStatus") }}
        </button>
      </header>
      <p v-if="error" role="alert" class="error">{{ error }}</p>
      <p v-if="!loaded && !error" class="hint empty-state" role="status">{{ t("mcpAccess.loading") }}</p>
      <p v-else-if="loaded && !rows.length" class="hint empty-state" role="status">{{ refreshNote || t("mcpAccess.empty") }}</p>
      <p v-else-if="refreshNote && !error" class="hint" role="status">{{ refreshNote }}</p>
      <article v-for="row in rows" :key="row.id" class="credential">
        <div class="credential-header">
          <button type="button" class="credential-toggle" :disabled="expired(row)"
            :aria-label="t('mcpAccess.configAria', { name: row.label || t('mcpAccess.defaultAgentName') })" :aria-expanded="selected === row.id"
            :aria-controls="!expired(row) ? 'mcp-config-' + row.id : undefined"
            @click="select(selected === row.id ? '' : row.id)">
            <span class="chevron" aria-hidden="true"></span>
            <span class="credential-info">
              <span class="credential-name"><strong>{{ row.label || t("mcpAccess.defaultAgentName") }}</strong><code>{{ row.prefix }}…</code></span>
              <span class="credential-meta">
                <span>{{ row.allow_admin ? t("mcpAccess.scopeAdmin") : t("mcpAccess.scopeStandard") }}</span>
                <span>{{ row.expires_at ? t("mcpAccess.expiresAt", { time: formatTime(row.expires_at) }) : t("mcpAccess.neverExpires") }}</span>
              </span>
              <span class="connection" :class="{ used: row.last_used_at && !expired(row) }">
                <span class="connection-dot" aria-hidden="true"></span>
                {{ expired(row) ? t("mcpAccess.expired") : row.last_used_at ? t("mcpAccess.lastConnected", { time: formatTime(row.last_used_at) }) : t("mcpAccess.waitingConnect") }}
                <span v-if="row.last_client && !expired(row)" class="client">{{ row.last_client }}</span>
              </span>
            </span>
          </button>
          <ConfirmButton :label="t('mcpAccess.revoke')" :confirm-text="t('mcpAccess.revokeConfirmBtn')" :cancel-text="t('settings.cancel')" :disabled="!!revoking"
            :message="t('mcpAccess.revokeConfirmMsg')" @confirm="revoke(row.id)" />
        </div>
        <div v-if="!expired(row)" :id="'mcp-config-' + row.id" :hidden="selected !== row.id">
          <McpCredentialConfig v-if="selected === row.id" :id="row.id" @prefix="row.prefix = $event" />
        </div>
      </article>
    </section>
  </div>
</template>

<style scoped>
.access-panel { min-width: 0; container: mcp-access / inline-size; }
.access-panel .card-head { align-items: center; }
.access-panel .card-head .card-title { margin: 0; }
.access-form { display: grid; gap: 20px; margin-top: 20px; }
.form-fields { display: grid; grid-template-columns: minmax(0, 2fr) minmax(9rem, 1fr); gap: 16px; }
.access-form .field { min-width: 0; gap: 7px; margin: 0; }
.access-form input:not([type="checkbox"]), .access-form select { width: 100%; min-width: 0; height: 38px; }
.form-footer { display: flex; flex-wrap: wrap; align-items: center; gap: 14px 22px; padding-top: 16px; border-top: 1px solid var(--line); }
.form-footer > .btn { margin-inline-start: auto; }
.scope-option label { display: inline-flex; align-items: center; gap: 9px; min-height: 32px; cursor: pointer; font-size: 13px; }
.scope-option input { flex: none; width: 16px; height: 16px; margin: 0; accent-color: var(--ink); }
.scope-option p { margin: 2px 0 0 25px; }
.access-panel .empty-state { margin: 16px 0 0; }
.credential { border-top: 1px solid var(--line); padding-block: 16px; min-width: 0; }
.card-head + .credential { margin-top: 14px; }
.credential:last-child { padding-bottom: 0; }
.credential-header { display: flex; align-items: flex-start; gap: 12px; }
.credential-toggle { flex: 1; display: flex; align-items: flex-start; gap: 11px; min-width: 0; padding: 4px 0; border: 0; border-radius: 4px; background: none; text-align: left; color: var(--ink); }
.credential-toggle:disabled { cursor: default; }
.credential-toggle:focus-visible { outline: 2px solid var(--seal); outline-offset: 4px; }
.chevron { flex: none; width: 7px; height: 7px; margin: 6px 2px 0; border: solid var(--muted); border-width: 0 1.5px 1.5px 0; transform: rotate(-45deg); }
.credential-toggle[aria-expanded="true"] .chevron { transform: rotate(45deg); }
.credential-toggle:disabled .chevron { visibility: hidden; }
.credential-info { display: grid; gap: 6px; min-width: 0; overflow-wrap: anywhere; }
.credential-name, .credential-meta, .connection { display: flex; align-items: baseline; flex-wrap: wrap; }
.credential-name { gap: 4px 12px; }
.credential-name strong { font-size: 15px; line-height: 1.4; }
.credential-name code { font-size: 12px; color: var(--muted); }
.credential-meta, .connection { gap: 4px 10px; font-size: 12px; line-height: 1.5; color: var(--muted); }
.credential-meta span + span::before { content: "·"; margin-right: 9px; }
.connection { align-items: center; gap: 6px; }
.connection-dot { flex: none; width: 6px; height: 6px; border-radius: 50%; background: #a39c91; }
.used .connection-dot { background: #328157; }
.client { padding-inline-start: 7px; border-inline-start: 1px solid var(--line); }
@container mcp-access (max-width: 31rem) {
  .form-fields { grid-template-columns: minmax(0, 1fr); }
  .form-footer { align-items: flex-start; flex-direction: column; }
  .form-footer > .btn { margin-inline-start: 0; }
}
</style>
