<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { modelApi, type ModelConnection, type ModelConnectionInput, type ModelEffort, type ModelPreset, type ModelScope, type ModelTestResult, type ModelTier, type ModelsOverview } from "../api";
import { t, type MessageKey } from "../i18n";

const PROVIDER_KEYS: Record<string, MessageKey> = {
  ark: "models.provider.ark",
  openai: "models.provider.openai",
  siliconflow: "models.provider.siliconflow",
  ollama: "models.provider.ollama",
  anthropic: "models.provider.anthropic",
  deepseek: "models.provider.deepseek",
  openrouter: "models.provider.openrouter",
  custom: "models.provider.custom",
};

function providerLabel(p: { id: string; label: string }): string {
  const key = PROVIDER_KEYS[p.id];
  return key ? t(key) : p.label;
}
import ConfirmButton from "./ConfirmButton.vue";

const props = withDefaults(defineProps<{ scope?: ModelScope }>(), { scope: "personal" });
const emit = defineEmits<{ changed: [] }>();
const PROVIDER_BASE: Record<string, string> = {
  ark: "https://ark.cn-beijing.volces.com/api/plan",
  anthropic: "https://api.anthropic.com",
  ollama: "http://host.docker.internal:11434",
  deepseek: "https://api.deepseek.com/anthropic",
  openrouter: "https://openrouter.ai/api",
};
type Slot = "default" | Exclude<ModelTier, "">;
const selectedModel = ref<Record<string, string>>({});
function activeModel(c: ModelConnection) { return c.models.find(m => m.id === selectedModel.value[c.id]) || c.models[0]; }
type ModelRow = { id?: string; name: string; model: string; tier: ModelTier; effort: ModelEffort };
type Form = { id: string; name: string; provider: string; base_url: string; api_key: string; has_key: boolean; clear_key: boolean; models: ModelRow[]; keyPreset: string };
const data = ref<ModelsOverview | null>(null);
const layer = computed(() => data.value?.[props.scope]);
const enterpriseProviders = computed(() => (data.value?.enterprise.connections || [])
  .map(c => ({ ...c, models: c.models.filter(m => m.has_key) }))
  .filter(c => c.models.length));
const defaultLabel = computed(() => {
  const current = data.value?.resolved;
  if (!current?.configured) return t("models.notConfigured");
  const source = current.layer === "env" ? t("models.sourceEnv") : current.layer === "personal" ? t("models.sourcePersonal") : t("models.sourceEnterprise");
  const provider = current.connection_name || enterpriseProviders.value.find(c => c.models.some(m => m.id === current.preset_id))?.name;
  return [source, provider].filter(Boolean).join(" · ") + " / " + current.model;
});
const canEdit = computed(() => props.scope === "personal" || !!data.value?.can_edit_enterprise);
const error = ref("");
const hint = ref("");
const busy = ref(false);
const form = ref<Form | null>(null);
const discovered = ref<{ id: string; name: string }[]>([]);
const discovering = ref(false);
const discoveryHint = ref("");
const testing = ref<Record<string, boolean>>({});
const results = ref<Record<string, ModelTestResult>>({});
const emptyRow = (): ModelRow => ({ name: "", model: "", tier: "", effort: "" });

async function load() {
  try { data.value = await modelApi.overview(); }
  catch (e) { error.value = e instanceof Error ? e.message : t("models.errLoad"); }
}
function edit(connection?: ModelConnection) {
  error.value = ""; hint.value = ""; discovered.value = []; discoveryHint.value = "";
  form.value = connection ? {
    id: connection.id, name: connection.name, provider: connection.provider, base_url: connection.base_url,
    api_key: "", has_key: connection.has_key, clear_key: false, keyPreset: connection.models[0]?.id || "",
    models: connection.models.map(p => ({ id: p.id, name: p.name, model: p.model, tier: p.tier, effort: p.effort || "" })),
  } : { id: "", name: "", provider: "custom", base_url: "", api_key: "", has_key: false, clear_key: false, models: [emptyRow()], keyPreset: "" };
}
function onProvider() {
  if (!form.value) return;
  if (!form.value.base_url || Object.values(PROVIDER_BASE).includes(form.value.base_url)) {
    form.value.base_url = PROVIDER_BASE[form.value.provider] || "";
  }
  const row = form.value.models[0];
  if (form.value.provider === "deepseek" && row && !row.model) row.model = "deepseek-v4.1-flash";
  if (form.value.provider === "ollama" && !form.value.has_key && !form.value.api_key) form.value.api_key = "ollama";
  else if (form.value.provider !== "ollama" && form.value.api_key === "ollama") form.value.api_key = "";
}
async function discover() {
  const f = form.value;
  if (!f) return;
  discovering.value = true; discoveryHint.value = "";
  try {
    const result = await modelApi.discover({ base_url: f.base_url.trim(), api_key: f.api_key.trim(), ...(f.keyPreset ? { preset_id: f.keyPreset } : {}) });
    if (form.value !== f) return;
    discovered.value = result.models;
    discoveryHint.value = result.message;
  } catch (e) { if (form.value === f) discoveryHint.value = e instanceof Error ? e.message : t("models.errDiscover"); }
  finally { discovering.value = false; }
}
function addDiscovered(model: { id: string; name: string }) {
  if (!form.value || form.value.models.some(row => row.model === model.id)) return;
  const row = { model: model.id, name: model.name, tier: "" as ModelTier, effort: "" as ModelEffort };
  const empty = form.value.models.findIndex(m => !m.model.trim() && !m.name.trim());
  if (empty >= 0) form.value.models.splice(empty, 1, row);
  else form.value.models.push(row);
}
async function saveForm() {
  const f = form.value;
  if (!f || busy.value) return;
  busy.value = true; error.value = ""; hint.value = "";
  const payload: ModelConnectionInput = {
    name: f.name.trim(), provider: f.provider, base_url: f.base_url.trim(),
    models: f.models.map(m => ({ ...m, name: m.name.trim(), model: m.model.trim() })),
  };
  if (f.api_key.trim()) payload.api_key = f.api_key.trim();
  else if (f.clear_key) payload.clear_key = true;
  try {
    await modelApi.saveConnection(props.scope, payload, f.id || undefined);
    form.value = null; hint.value = f.api_key.trim() || (f.has_key && !f.clear_key)
      ? t("models.savedReady") : t("models.savedNeedKey");
    await load(); emit("changed");
  } catch (e) { error.value = e instanceof Error ? e.message : t("models.errSave"); }
  finally { busy.value = false; }
}
async function testPreset(p: ModelPreset) {
  testing.value[p.id] = true;
  try { results.value[p.id] = await modelApi.test({ preset_id: p.id }); }
  catch (e) { results.value[p.id] = { ok: false, latency_ms: null, status: null, message: e instanceof Error ? e.message : t("models.errTest") }; }
  finally { testing.value[p.id] = false; }
}
async function removeConnection(c: ModelConnection) {
  try {
    await modelApi.removeConnection(c.scope, c.id);
    if (form.value?.id === c.id) form.value = null;
    await load(); emit("changed");
  } catch (e) { error.value = e instanceof Error ? e.message : t("models.errDelete"); }
}
async function setSlot(slot: Slot, value: string) {
  try { await modelApi.setSlots(props.scope, { [slot]: value || null }); await load(); emit("changed"); }
  catch (e) { error.value = e instanceof Error ? e.message : t("models.errSave"); }
}
function resultOf(p: ModelPreset) { return results.value[p.id] || p.last_test; }
onMounted(load);
defineExpose({ load });
</script>

<template>
  <section class="card-block model-presets">
    <div class="card-head">
      <div>
        <h2 class="card-title">{{ props.scope === 'enterprise' ? t('models.titleEnterprise') : t('models.titlePersonal') }}</h2>
        <p class="hint">{{ t('models.subtitle') }}</p>
      </div>
      <button v-if="canEdit" class="btn" type="button" :disabled="busy" @click="edit()">{{ t('models.addProvider') }}</button>
    </div>
    <p class="hint">{{ props.scope === 'enterprise' ? t('models.hintEnterprise') : t('models.hintPersonal') }}</p>
    <p v-if="data?.env" class="hint">{{ t('models.envModelHint', { model: data.env.model }) }}</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="hint" class="hint ok-hint" role="status">{{ hint }}</p>

    <label v-if="scope === 'personal' && layer" class="field personal-default">{{ t('models.personalDefault') }}
      <select :value="layer.default || ''" :disabled="busy" @change="setSlot('default', ($event.target as HTMLSelectElement).value)">
        <option value="">{{ t('models.followDefault') }}</option>
        <optgroup v-for="c in [...layer.connections, ...enterpriseProviders].filter(c => c.has_key)" :key="c.id" :label="c.name">
          <option v-for="m in c.models" :key="m.id" :value="m.id">{{ m.name }}</option>
        </optgroup>
      </select>
    </label>
    <details v-if="layer?.presets.length" class="routing">
      <summary>{{ t('models.routingSummary') }}</summary>
      <div class="mp-slots">
        <label v-for="slot in ([...(scope === 'enterprise' ? ['default'] : []), ...(data?.tiers || [])] as Slot[])" :key="slot" class="field">
          {{ slot }}
          <select :value="layer[slot] || ''" :disabled="!canEdit || busy" @change="setSlot(slot, ($event.target as HTMLSelectElement).value)">
            <option value="">{{ t('models.slotAuto') }}</option>
            <optgroup v-for="c in layer.connections" :key="c.id" :label="c.name"><option v-for="m in c.models" :key="m.id" :value="m.id">{{ m.name }}</option></optgroup>
          </select>
        </label>
      </div>
    </details>

    <form v-if="form && canEdit" class="mp-form" @submit.prevent="saveForm">
      <fieldset :disabled="busy">
        <legend>{{ form.id ? t('models.editProviderTitle') : t('models.addProviderTitle') }}</legend>
        <p class="hint">{{ t('models.compatHint') }}</p>
        <div class="form-grid">
          <label class="field">{{ t('models.presetName') }}<input v-model="form.name" :placeholder="t('models.presetNamePlaceholder')" /></label>
          <p v-if="['openai','siliconflow'].includes(form.provider)" class="hint">{{ t('models.gatewayHint') }}</p>
          <label class="field">{{ t('models.provider') }}<select v-model="form.provider" @change="onProvider"><option v-for="p in data?.providers || []" :key="p.id" :value="p.id">{{ providerLabel(p) }}</option></select></label>
          <label class="field">{{ t('models.baseUrl') }}<input v-model="form.base_url" type="url" required :placeholder="t('models.baseUrlPlaceholder')" /></label>
          <label class="field">{{ t('models.apiKey') }}<input v-model="form.api_key" type="password" autocomplete="new-password" :placeholder="form.has_key ? t('models.apiKeyKeep') : t('models.apiKeyShared')" /></label>
        </div>
        <label v-if="form.has_key" class="check-row"><input v-model="form.clear_key" type="checkbox" /> {{ t('models.clearKey') }}</label>
        <div class="model-list-head">
          <h3>{{ t('models.modelsHeading') }} <span class="muted">{{ form.models.length }}</span></h3>
          <button class="btn compact" type="button" :disabled="discovering || form.clear_key || !form.base_url || (!form.has_key && !form.api_key)" @click="discover">{{ discovering ? t('models.discovering') : t('models.discoverBtn') }}</button>
        </div>
        <p class="hint">{{ t('models.discoverHint') }}</p>
        <p v-if="discoveryHint" class="hint" role="status">{{ discoveryHint }}</p>
        <div v-if="discovered.length" class="model-catalog" :aria-label="t('models.catalogAria')">
          <button v-for="m in discovered" :key="m.id" class="btn compact" type="button" :disabled="form.models.some(row => row.model === m.id)" @click="addDiscovered(m)">{{ form.models.some(row => row.model === m.id) ? t('models.added') : t('models.addPrefix') }} {{ m.id }}</button>
        </div>
        <div v-for="(m, i) in form.models" :key="m.id || i" class="model-row">
          <label class="field">{{ t('models.modelId') }}<input v-model="m.model" required :aria-label="t('models.modelIdAria', { n: i + 1 })" :placeholder="t('models.modelIdPlaceholder')" /></label>
          <label class="field">{{ t('models.displayName') }}<input v-model="m.name" :aria-label="t('models.displayNameAria', { n: i + 1 })" :placeholder="t('models.displayNamePlaceholder')" /></label>
          <label class="field">{{ t('models.shortcut') }}<select v-model="m.tier"><option value="">{{ t('models.slotNone') }}</option><option v-for="tier in data?.tiers" :key="tier">{{ tier }}</option></select></label>
          <label class="field">{{ t('models.effort') }}<select v-model="m.effort" :aria-label="t('models.effortAria', { n: i + 1 })"><option value="">{{ t('models.slotDefault') }}</option><option v-for="level in data?.effort_levels" :key="level">{{ level }}</option></select></label>
          <button class="btn ghost" type="button" :disabled="form.models.length === 1" :aria-label="t('models.removeModelAria', { n: i + 1 })" @click="form.models.splice(i, 1)">{{ t('models.remove') }}</button>
        </div>
        <button class="btn compact" type="button" :disabled="form.models.length >= 100" @click="form.models.push(emptyRow())">{{ t('models.addModel') }}</button>
        <div class="form-actions toolbar wrap">
          <button class="btn primary" type="submit">{{ busy ? t('models.saving') : t('models.savePreset') }}</button>
          <button class="btn ghost" type="button" @click="form = null">{{ t('models.cancel') }}</button>
        </div>
      </fieldset>
    </form>

    <section v-if="data && props.scope === 'personal' && !layer?.connections.length && !form" class="enterprise-overview" :aria-label="t('models.availableEnterprise')">
      <h3>{{ t('models.availableEnterprise') }}</h3>
      <p class="model-default">{{ t('models.currentDefault') }} <strong>{{ defaultLabel }}</strong></p>
      <div v-if="enterpriseProviders.length" class="provider-grid">
        <article v-for="c in enterpriseProviders" :key="c.id" class="provider-card">
          <header><strong>{{ c.name }}</strong><span class="muted">{{ t('models.modelCount', { n: c.models.length }) }}</span></header>
          <ul><li v-for="m in c.models" :key="m.id"><span>{{ m.name || m.model }}</span><small v-if="m.name && m.name !== m.model">{{ m.model }}</small></li></ul>
        </article>
      </div>
      <p v-else class="hint">{{ t('models.noEnterpriseModels') }}</p>
    </section>
    <p v-else-if="data && !layer?.connections.length && !form" class="muted">{{ t('models.noProviders') }}</p>
    <div class="provider-grid">
      <article v-for="c in layer?.connections" :key="c.id" class="provider-card">
        <header><strong>{{ c.name }}</strong><span class="muted">{{ t('models.modelCount', { n: c.models.length }) }}</span></header>
        <small class="muted provider-url">{{ c.base_url }}</small>
        <div class="model-chips" :aria-label="t('models.selectModelAria')">
          <button v-for="m in c.models" :key="m.id" type="button" :aria-pressed="activeModel(c).id === m.id" @click="selectedModel[c.id] = m.id">{{ m.name }}</button>
        </div>
        <p class="model-detail">{{ activeModel(c).model }} · effort {{ activeModel(c).effort || 'default' }}</p>
        <p v-if="resultOf(activeModel(c))" class="mp-result" :class="resultOf(activeModel(c))?.ok ? 'ok' : 'bad'">{{ resultOf(activeModel(c))?.message }}</p>
        <footer class="toolbar wrap"><span v-if="!c.has_key" class="muted">{{ t('models.keyPending') }}</span>
          <button class="btn compact" type="button" :disabled="!c.has_key || testing[activeModel(c).id]" @click="testPreset(activeModel(c))">{{ testing[activeModel(c).id] ? t('models.testing') : t('models.testModel') }}</button>
          <template v-if="canEdit"><button class="btn compact" type="button" :disabled="busy" @click="edit(c)">{{ t('models.editPreset') }}</button>
            <ConfirmButton :label="t('models.delete')" :confirm-text="t('models.deleteConfirmBtn')" :cancel-text="t('models.cancel')" btn-class="btn compact danger" :message="t('models.deleteConfirmMsg', { name: c.name })" @confirm="removeConnection(c)" /></template>
        </footer>
      </article>
    </div>
  </section>
</template>

<style scoped>
.enterprise-overview { margin-top: 20px; border-top: 1px solid var(--line); padding-top: 16px; }
.enterprise-overview h3 { font-size: 15px; margin: 0; }
.model-default { font-size: 13px; overflow-wrap: anywhere; }
.model-default strong { margin-inline-start: 6px; }
.enterprise-overview ul { list-style: none; padding: 0; margin: 0; }
.enterprise-overview li { display: flex; gap: 4px 10px; flex-wrap: wrap; align-items: baseline; padding: 6px 0; overflow-wrap: anywhere; }
.enterprise-overview li + li { border-top: 1px solid var(--line); }
.enterprise-overview small { color: var(--muted); }
.mp-slots { display: flex; flex-wrap: wrap; gap: 14px; margin-top: 16px; }
.mp-slots .field { min-width: 170px; flex: 1; }
.routing { margin: 16px 0; }
.routing summary { cursor: pointer; }
.provider-grid { display: grid; grid-template-columns: repeat(auto-fill,minmax(min(100%,260px),1fr)); gap: 16px; margin-top: 18px; }
.provider-card { display: flex; flex-direction: column; min-width: 0; gap: 10px; border: 1px solid var(--line); border-radius: 14px; padding: 18px; background: var(--paper,#faf8f4); }
.provider-card header { display: flex; align-items: baseline; gap: 8px; justify-content: space-between; }
.provider-card header strong, .provider-url, .model-detail { overflow-wrap: anywhere; }
.provider-card header span { white-space: nowrap; font-size: 12px; }
.model-chips { display: flex; gap: 5px; flex-wrap: wrap; }
.model-chips button { max-width: 100%; overflow-wrap: anywhere; border: 1px solid var(--line); background: white; border-radius: 12px; padding: 4px 9px; cursor: pointer; }
.model-chips button[aria-pressed=true] { background: var(--ink); color: white; }
.provider-card footer { margin-top: auto; border-top: 1px solid var(--line); padding-top: 10px; }
.model-detail { margin: 0; font-size: 12px; }
.mp-result { width: 100%; font-size: 13px; }
.mp-result.ok { color: var(--good); }
.mp-result.bad { color: var(--danger); }
.mp-form { container: provider / inline-size; margin-top: 20px; padding: 20px; border: 1px solid var(--line); border-radius: 12px; }
.mp-form fieldset { border: 0; padding: 0; margin: 0; min-width: 0; }
.mp-form legend { font-size: 16px; font-weight: 600; }
.model-list-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; }
.model-row { display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 2fr) repeat(2, minmax(80px, 1fr)) auto; gap: 12px; align-items: end; padding: 12px 0; border-top: 1px solid var(--line); }
.model-row .field { margin: 0; }
.model-row input, .model-row select { width: 100%; min-width: 0; }
.model-catalog { display: flex; flex-wrap: wrap; gap: 6px; max-height: 180px; overflow: auto; margin: 12px 0; }
.form-actions { margin-top: 20px; }
@container provider (max-width: 580px) {
  .model-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .model-row .btn { grid-column: 1/-1; justify-self: end; }
}
@container provider (max-width: 280px) {
  .model-row { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 760px) { .mp-form { padding: 14px; } }
</style>
