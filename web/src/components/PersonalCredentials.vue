<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { request } from "../api";
import type { System } from "../connectors";
import { t } from "../i18n";
import ConfirmButton from "./ConfirmButton.vue";

type AccountSystem = Pick<System, "id" | "name" | "slug" | "personal_credential_fields" | "credentials">;
const base = "/api/me/connector-credentials";
const systems = ref<AccountSystem[]>([]);
const active = ref("");
const environment = ref<"test" | "prod">("prod");
const current = computed(() => systems.value.find(s => s.id === active.value));
const values = ref<Record<string, string>>({});
const status = ref(""), error = ref(""), busy = ref(false), loading = ref(true);
const configured = computed(() => current.value?.credentials[environment.value].keys || []);
const environmentLabel = computed(() =>
  environment.value === "prod" ? t("settings.creds.envProdShort") : t("settings.creds.envTestShort"),
);

function resetForm() {
  values.value = {};
  status.value = "";
  error.value = "";
}

async function load() {
  loading.value = true;
  error.value = "";
  try {
    systems.value = (await request<{ connectors: AccountSystem[] }>(base)).connectors;
    active.value = systems.value[0]?.id || "";
  } catch (e) { error.value = e instanceof Error ? e.message : t("settings.creds.errLoad"); }
  finally { loading.value = false; }
}

async function save(clear = false) {
  if (!current.value || busy.value) return;
  const id = current.value.id;
  const fields = Object.fromEntries(Object.entries(values.value).filter(([, value]) => value));
  busy.value = true;
  error.value = ""; status.value = "";
  try {
    const path = base + "/" + encodeURIComponent(id);
    const updated = clear
      ? await request<AccountSystem>(path + "?environment=" + environment.value, { method: "DELETE" })
      : await request<AccountSystem>(path, { method: "PUT", body: JSON.stringify({ environment: environment.value, credentials: fields }) });
    systems.value = systems.value.map(s => s.id === id ? updated : s);
    values.value = {};
    status.value = t(clear ? "settings.creds.cleared" : "settings.creds.saved", { env: environmentLabel.value });
  } catch (e) { error.value = e instanceof Error ? e.message : t("settings.creds.errSave"); }
  finally { busy.value = false; }
}
onMounted(load);
</script>

<template>
  <section class="card-block">
    <header class="card-head"><div><h2>{{ t("settings.creds.title") }}</h2><p class="muted">{{ t("settings.creds.subtitle") }}</p></div></header>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="loading" role="status">{{ t("settings.creds.loading") }}</p>
    <button v-else-if="error && !current" class="btn sm" @click="load">{{ t("settings.creds.reload") }}</button>
    <p v-else-if="!current" class="muted">{{ t("settings.creds.empty") }}</p>
    <form v-if="current" @submit.prevent="save()">
      <fieldset :disabled="busy">
        <div class="choices">
          <label class="field">{{ t("settings.creds.systemLabel") }}<select v-model="active" @change="resetForm"><option v-for="s in systems" :key="s.id" :value="s.id">{{ s.name }}</option></select></label>
          <label class="field">{{ t("settings.creds.envLabel") }}<select v-model="environment" @change="resetForm"><option value="prod">{{ t("settings.creds.envProd") }}</option><option value="test">{{ t("settings.creds.envTest") }}</option></select></label>
        </div>
        <label v-for="key in current.personal_credential_fields" :key="key" class="field">
          <span>{{ key }} <small class="muted">{{ configured.includes(key) ? t("settings.creds.configured") : t("settings.creds.pending") }}</small></span>
          <input v-model="values[key]" type="password" autocomplete="new-password" :placeholder="configured.includes(key) ? t('settings.creds.placeholderKeep') : t('settings.creds.placeholderInput')" />
        </label>
        <div class="toolbar">
          <button type="submit" class="btn primary" :disabled="busy || !Object.values(values).some(Boolean)">{{ t("settings.creds.save") }}</button>
          <ConfirmButton v-if="configured.length" :label="t('settings.creds.clearBtn')" :confirm-text="t('settings.creds.clearConfirmBtn')" :cancel-text="t('settings.cancel')" :message="t('settings.creds.clearConfirmMsg', { name: current.name, env: environmentLabel })" @confirm="save(true)" />
        </div>
      </fieldset>
    </form>
    <p v-if="status" role="status">{{ status }}</p>
  </section>
</template>

<style scoped>
fieldset { min-width: 0; margin: 0; padding: 0; border: 0; display: grid; gap: 14px; }
.choices { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(12rem, 100%), 1fr)); gap: 12px; }
.field { margin: 0; }
.field small { margin-inline-start: 6px; font-weight: normal; }
.toolbar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
</style>
