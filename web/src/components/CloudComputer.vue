<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { cloudApi, formatBytes, formatTime, type CloudPythonStatus, type CloudStatus } from "../api";
import { t } from "../i18n";
import ConfirmButton from "./ConfirmButton.vue";
import NavIcon from "./NavIcon.vue";

const data = ref<CloudStatus | null>(null);
const py = ref<CloudPythonStatus | null>(null);
const pyQuery = ref("");
const techDetailsOpen = ref(false);
const showPyModal = ref(false);
const pyInput = ref("");
const pyBusy = ref(false);
const error = ref("");
const hint = ref("");
const busy = ref("");
const form = ref({ name: "", value: "" });
const showForm = ref(false);
let timer: number | undefined;

const dockerMode = computed(() => data.value?.mode === "docker");
const localMode = computed(() => data.value?.mode === "local");
const container = computed(() => data.value?.container ?? null);
const localInfo = computed(() => data.value?.local ?? null);
const containerExists = computed(() => {
  const state = container.value?.state;
  return !!state && !["missing", "unavailable"].includes(state);
});
const canControl = computed(() => !!container.value?.docker_available && !busy.value);
const pillClass = computed(() => ({
  published: localMode.value || container.value?.state === "running",
  disabled: !localMode.value && container.value?.state !== "running",
}));
const stateLabel = computed(() => {
  const box = container.value;
  if (!box) return "";
  if (box.state === "running") return t("sandbox.stateRunning");
  if (box.state === "sleeping") return t("sandbox.stateSleeping");
  if (box.state === "restarting") return t("sandbox.stateRestarting");
  if (box.state === "missing") return t("sandbox.stateMissing");
  if (box.state === "unavailable") return t("sandbox.stateUnavailable");
  return box.state_label;
});
const disk = computed(() => (localMode.value ? localInfo.value?.disk : container.value?.disk));
const diskCards = computed(() => {
  const d = disk.value;
  if (!d) return [];
  const sessions = d.sessions_total;
  const cards = [
    { key: "shared", label: t("sandbox.diskShared"), value: t("sandbox.diskSharedValue", { files: d.shared?.files ?? 0, size: formatBytes(d.shared?.bytes) }) },
    { key: "sessions", label: t("sandbox.diskSessions"), value: t("sandbox.diskSessionsValue", { count: sessions?.count ?? 0, size: formatBytes(sessions?.bytes) }) },
    { key: "browser_state", label: t("sandbox.diskBrowserState"), value: formatBytes(d.browser_state?.bytes) },
    { key: "browser_cache", label: t("sandbox.diskBrowserCache"), value: formatBytes(d.browser_cache?.bytes) },
    { key: "env_cache", label: t("sandbox.diskEnvCache"), value: formatBytes(d.env_cache?.bytes) },
  ];
  if (!localMode.value) {
    cards.push({ key: "container", label: t("sandbox.diskContainer"), value: formatBytes(d.container_bytes) });
  }
  cards.push({ key: "total", label: t("sandbox.diskTotal"), value: formatBytes(d.total?.bytes) });
  return cards;
});
const statusNote = computed(() => {
  const status = data.value;
  const box = container.value;
  if (!status) return "";
  if (localMode.value && !status.enabled) {
    return localInfo.value?.state === "preparing" ? t("sandbox.localPreparing") : t("sandbox.localPaused");
  }
  const image = box?.image_present;
  if (box?.docker_available === false) {
    return box.docker_error
      ? t("sandbox.dockerUnavailableDetail", { detail: box.docker_error })
      : t("sandbox.dockerUnavailable");
  }
  if (box?.state === "missing") {
    return image === false ? t("sandbox.missingNoImage") : t("sandbox.missingReady");
  }
  return "";
});

const userPackages = computed(() => (py.value?.packages || []).filter((pkg) => pkg.user));

const filteredPackages = computed(() => {
  const items = py.value?.packages || [];
  const q = pyQuery.value.trim().toLowerCase();
  if (!q) return items;
  return items.filter((pkg) => pkg.name.toLowerCase().includes(q));
});

async function loadPython() {
  try {
    py.value = await cloudApi.pythonStatus();
  } catch {
    // non-fatal when container is offline
  }
}

async function load() {
  try {
    data.value = await cloudApi.status();
    error.value = "";
    await loadPython();
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  }
}

async function act(action: "start" | "sleep" | "restart") {
  busy.value = action;
  hint.value = "";
  error.value = "";
  try {
    data.value = await cloudApi.action(action);
    hint.value = {
      start: t("sandbox.actionStarted"),
      sleep: t("sandbox.actionSlept"),
      restart: t("sandbox.actionRestarted"),
    }[action];
    await loadPython();
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = "";
  }
}

async function installPackages() {
  const specs = pyInput.value
    .split(/[\s,，\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (!specs.length) {
    error.value = t("sandbox.pyEmptyError");
    return;
  }
  pyBusy.value = true;
  error.value = "";
  hint.value = "";
  try {
    py.value = await cloudApi.installPython(specs);
    pyInput.value = "";
    showPyModal.value = false;
    hint.value = t("sandbox.pyInstalled", { specs: specs.join(", ") });
    await load();
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    pyBusy.value = false;
  }
}

async function resetPackages() {
  pyBusy.value = true;
  error.value = "";
  hint.value = "";
  try {
    py.value = await cloudApi.resetPython();
    hint.value = t("sandbox.pyResetDone");
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    pyBusy.value = false;
  }
}

async function saveEnv() {
  const name = form.value.name.trim();
  if (!name || !form.value.value) {
    error.value = t("sandbox.envRequired");
    return;
  }
  busy.value = "env";
  error.value = "";
  try {
    const res = await cloudApi.putEnv(name, form.value.value);
    if (data.value) data.value.env = res.env;
    form.value = { name: "", value: "" };
    showForm.value = false;
    hint.value = t("sandbox.envSaved", { name });
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = "";
  }
}

async function removeEnv(name: string) {
  busy.value = "env";
  try {
    const res = await cloudApi.deleteEnv(name);
    if (data.value) data.value.env = res.env;
    hint.value = t("sandbox.envDeleted", { name });
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = "";
  }
}

onMounted(() => {
  load();
  timer = window.setInterval(load, 15000);
});
onUnmounted(() => window.clearInterval(timer));
</script>

<template>
  <section class="card-block cloud-computer">
    <div class="card-head">
      <div>
        <h2 class="card-title">{{ localMode ? t("sandbox.localTitle") : t("sandbox.title") }}</h2>
        <p v-if="localMode" class="hint">{{ t("sandbox.localSubtitle") }}</p>
        <p v-else class="hint">
          {{ t("sandbox.subtitlePrefix") }}<strong>{{ t("sandbox.subtitleHighlight") }}</strong>{{ t("sandbox.subtitleSuffix") }}
        </p>
      </div>
      <div v-if="localMode" class="card-actions">
        <span class="pill" :class="data?.enabled ? 'published' : 'disabled'" data-test="cloud-state">
          {{ data?.enabled ? t("sandbox.localBadge") : localInfo?.state === "preparing" ? t("sandbox.localPending") : t("sandbox.stateUnavailable") }}
        </span>
      </div>
      <div v-else-if="container" class="card-actions">
        <span class="pill" :class="pillClass" data-test="cloud-state">{{ stateLabel }}</span>
        <button class="btn compact" type="button" :disabled="!canControl || container.state === 'running'" @click="act('start')">{{ t("sandbox.wake") }}</button>
        <button class="btn compact" type="button" :disabled="!canControl || container.state !== 'running'" @click="act('sleep')">{{ t("sandbox.sleep") }}</button>
        <button class="btn compact" type="button" :disabled="!canControl || container.state === 'missing'" @click="act('restart')">{{ t("sandbox.restart") }}</button>
      </div>
    </div>
    <p v-if="error && !showPyModal" class="error">{{ error }}</p>
    <p v-if="hint" class="notice-bar">{{ hint }}</p>
    <p v-if="statusNote" class="hint">{{ statusNote }}</p>

    <dl v-if="diskCards.length" class="cloud-facts">
      <dt>{{ t("sandbox.factDisk") }}</dt>
      <dd>
        <ul class="cloud-disk">
          <li v-for="card in diskCards" :key="card.key"><span class="muted">{{ card.label }}</span> {{ card.value }}</li>
        </ul>
      </dd>
    </dl>

    <div class="card-head env-head">
      <div>
        <h3 class="card-title">{{ t("sandbox.pyUserTitle") }}</h3>
        <p class="hint">
          <template v-if="py?.running">
            {{ userPackages.length ? t("sandbox.pyUserInstalledCount", { count: userPackages.length }) : t("sandbox.pyNoUserPackages") }}
          </template>
          <template v-else>
            {{ py?.reason || t("sandbox.pyDefaultHint") }}
          </template>
        </p>
      </div>
      <div v-if="dockerMode || localMode" class="card-actions">
        <button class="btn soft compact" type="button" :disabled="pyBusy || (localMode && !data?.enabled)" @click="error = ''; showPyModal = true">{{ t("sandbox.pyInstallBtn") }}</button>
        <ConfirmButton
          v-if="dockerMode && py && py.user_count > 0"
          :label="t('sandbox.pyResetBtn')"
          :confirm-text="t('sandbox.pyResetConfirmBtn')"
          :cancel-text="t('sandbox.cancel')"
          :message="t('sandbox.pyResetConfirmMsg')"
          :disabled="pyBusy"
          @confirm="resetPackages"
        />
      </div>
    </div>
    <ul v-if="py?.running && userPackages.length" class="py-list py-list-user">
      <li v-for="pkg in userPackages" :key="pkg.name" class="py-item">
        <code :title="pkg.name">{{ pkg.name }}</code>
        <span class="muted">{{ pkg.version }}</span>
      </li>
    </ul>

    <div class="card-head env-head">
      <div>
        <h3 class="card-title">{{ t("sandbox.envTitle") }}</h3>
        <p class="hint">{{ t("sandbox.envHint") }}</p>
      </div>
      <button class="btn compact" type="button" @click="showForm = !showForm">{{ showForm ? t("sandbox.cancel") : t("sandbox.addEnv") }}</button>
    </div>
    <form v-if="showForm" class="form-grid" @submit.prevent="saveEnv">
      <label class="field">{{ t("sandbox.envName") }}<input v-model="form.name" :placeholder="t('sandbox.envNamePlaceholder')" autocomplete="off" spellcheck="false" /></label>
      <label class="field">{{ t("sandbox.envValue") }}<input v-model="form.value" type="password" autocomplete="new-password" :placeholder="t('sandbox.envValuePlaceholder')" /></label>
      <div class="form-actions"><button class="btn primary" type="submit" :disabled="busy === 'env'">{{ t("sandbox.save") }}</button></div>
    </form>
    <p v-if="data && !data.env.length" class="muted">{{ t("sandbox.envEmpty") }}</p>
    <ul v-else-if="data" class="plain-list">
      <li v-for="item in data.env" :key="item.name">
        <code>{{ item.name }}</code>
        <span class="muted">{{ t("sandbox.envSet") }}{{ item.updated_at ? ` · ${formatTime(item.updated_at)}` : "" }}</span>
        <button class="btn ghost compact" type="button" @click="form = { name: item.name, value: '' }; showForm = true">{{ t("sandbox.overwrite") }}</button>
        <ConfirmButton
          :label="t('sandbox.delete')"
          :confirm-text="t('sandbox.deleteConfirmBtn')"
          :cancel-text="t('sandbox.cancel')"
          :message="t('sandbox.envDeleteConfirm', { name: item.name })"
          :disabled="busy === 'env'"
          @confirm="removeEnv(item.name)"
        />
      </li>
    </ul>

    <div v-if="(localMode && localInfo) || (containerExists && container) || py?.running" class="tech-drawer-wrap">
      <button
        type="button"
        class="tech-drawer-toggle"
        :aria-expanded="techDetailsOpen"
        @click="techDetailsOpen = !techDetailsOpen"
      >
        <span>{{ t("sandbox.techDetailsToggle") }}</span>
        <span v-if="py?.running" class="muted tech-drawer-meta">
          {{ t("sandbox.techDetailsMeta", { version: py.python_version, total: py.total_count }) }}
        </span>
        <NavIcon name="chevron-right" :size="14" class="tech-chevron" :class="{ open: techDetailsOpen }" />
      </button>

      <div v-if="techDetailsOpen" class="tech-drawer-body">
        <dl v-if="(localMode && localInfo) || (containerExists && container)" class="cloud-facts tech-facts">
          <template v-if="localMode && localInfo">
            <dt>{{ t("sandbox.localFactRuntime") }}</dt>
            <dd><code>{{ localInfo.platform }}</code> · Python <code>{{ localInfo.python_version }}</code></dd>
            <dt>{{ t("sandbox.localFactPython") }}</dt>
            <dd><code>{{ localInfo.python_executable }}</code></dd>
            <dt>{{ t("sandbox.localFactDataDir") }}</dt>
            <dd><code>{{ localInfo.data_dir }}</code></dd>
          </template>
          <template v-else-if="containerExists && container">
            <dt>{{ t("sandbox.factContainer") }}</dt>
            <dd>
              <code>{{ container.name }}</code>
              · {{ t("sandbox.factImage") }} <code>{{ container.image }}</code>
              <span v-if="container.image_present === false"> {{ t("sandbox.imageNotReady") }}</span>
            </dd>
            <dt v-if="container.started_at && container.state === 'running'">{{ t("sandbox.factStartedAt") }}</dt>
            <dd v-if="container.started_at && container.state === 'running'">{{ formatTime(container.started_at) }}</dd>
            <dt>{{ t("sandbox.factAutoSleep") }}</dt>
            <dd>{{ container.idle_seconds ? t("sandbox.idleMinutes", { minutes: Math.round(container.idle_seconds / 60) }) : t("sandbox.noAutoSleep") }}</dd>
          </template>
        </dl>

        <div v-if="py?.running" class="py-box">
          <div class="py-toolbar">
            <strong class="py-preinstalled-title">{{ t("sandbox.pyPreinstalledHeading") }}</strong>
            <input v-model="pyQuery" type="search" class="filter-search py-search" :aria-label="t('sandbox.pySearchPlaceholder')" :placeholder="t('sandbox.pySearchPlaceholder')" />
          </div>
          <div v-if="!filteredPackages.length" class="muted" style="font-size: 13px; padding: 8px 0">{{ t("sandbox.pyEmptyFilter") }}</div>
          <ul v-else class="py-list">
            <li v-for="pkg in filteredPackages" :key="pkg.name" class="py-item">
              <code :title="pkg.name">{{ pkg.name }}</code>
              <span class="muted">{{ pkg.version }}</span>
              <span v-if="pkg.user" class="tag">{{ t("sandbox.pyUserTag") }}</span>
            </li>
          </ul>
        </div>
      </div>
    </div>

    <div v-if="showPyModal" class="modal-mask" role="dialog" aria-modal="true" :aria-label="t('sandbox.pyModalTitle')" @click.self="showPyModal = false" @keydown.escape="showPyModal = false">
      <div class="modal-panel">
        <header class="modal-head">
          <h3 class="modal-title">{{ t("sandbox.pyModalTitle") }}</h3>
          <button class="btn ghost icon-btn" type="button" :aria-label="t('sandbox.close')" @click="showPyModal = false"><NavIcon name="close" :size="15" /></button>
        </header>
        <div class="modal-body">
          <p v-if="error" class="error">{{ error }}</p>
          <p class="hint">
            <template v-if="localMode">
              {{ t("sandbox.pyModalHintBefore") }}<code>scipy&gt;=1.14</code>{{ t("sandbox.pyModalHintLocalAfter") }}
            </template>
            <template v-else>
              {{ t("sandbox.pyModalHintBefore") }}<code>scipy&gt;=1.14</code>{{ t("sandbox.pyModalHintMid") }}<code>pip install --user</code>{{ t("sandbox.pyModalHintAfter") }}
            </template>
          </p>
          <label class="field">
            {{ t("sandbox.pyListLabel") }}
            <textarea v-model="pyInput" rows="4" :placeholder="t('sandbox.pyListPlaceholder')" />
          </label>
        </div>
        <footer class="modal-foot">
            <button class="btn ghost" type="button" @click="showPyModal = false">{{ t("sandbox.cancel") }}</button>
            <button class="btn primary" type="button" :disabled="pyBusy || !pyInput.trim()" @click="installPackages">
              {{ pyBusy ? t("sandbox.installing") : t("sandbox.install") }}
            </button>
        </footer>
      </div>
    </div>
  </section>
</template>

<style scoped>
.cloud-facts { display: grid; grid-template-columns: max-content 1fr; gap: 4px 12px; margin: 12px 0 4px; font-size: 13px; }
.cloud-facts dt { color: var(--muted); }
.cloud-facts dd { margin: 0; word-break: break-all; }
.cloud-disk { list-style: none; margin: 0; padding: 0; display: grid; gap: 2px; }
.cloud-disk li { word-break: break-word; }
.cloud-disk .muted { margin-right: 8px; }
.env-head { margin-top: 20px; padding-top: 16px; border-top: 1px solid var(--line); }
.card-actions { display: flex; gap: 6px; align-items: center; }
.py-box { margin-top: 10px; }
.py-toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.py-search { flex: 1 1 185px; max-width: 240px; }
.py-list { list-style: none; margin: 0; padding: 12px 14px; border: 1px solid var(--line); border-radius: 10px; background: var(--paper); max-height: 220px; overflow-y: auto; display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 210px), 1fr)); gap: 8px 16px; font-size: 13px; }
.py-item { display: flex; align-items: center; gap: 6px; min-width: 0; }
.py-item code { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.py-list-user { margin-top: 10px; }
.tech-drawer-wrap { margin-top: 20px; padding-top: 14px; border-top: 1px solid var(--line); }
.tech-drawer-toggle { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; border: 0; background: transparent; padding: 4px 0; font-size: 13px; font-weight: 500; color: var(--muted); cursor: pointer; }
.tech-drawer-toggle:hover { color: var(--ink); }
.tech-drawer-meta { font-size: 12px; font-weight: 400; }
.tech-chevron { transition: transform 140ms ease; }
.tech-chevron.open { transform: rotate(90deg); }
.tech-drawer-body { margin-top: 10px; padding: 12px 14px; border-radius: 10px; background: var(--surface-soft, #faf7f2); border: 1px solid var(--line); display: grid; gap: 12px; }
.tech-facts { margin: 0; }
.py-preinstalled-title { font-size: 12.5px; color: var(--ink); }
</style>
