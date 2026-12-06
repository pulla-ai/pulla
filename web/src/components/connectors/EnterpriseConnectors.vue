<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import RequestPreview from "./RequestPreview.vue";
import { request } from "../../api";
import { post } from "../../workApi";
import { defaultValues, drivers, path, type Capability, type Directory, type System } from "../../connectors";
import { t } from "../../i18n";
import DetailDrawer from "../DetailDrawer.vue";
import ConfirmButton from "../ConfirmButton.vue";
import CapabilityEditor from "./CapabilityEditor.vue";
import ParameterInput from "./ParameterInput.vue";

const route = useRoute(), page = ref(0);
let fetchId = 0;
const directory = ref<Directory>({ connectors: [], ungrouped: [] });
const selected = ref(""), system = ref<System>(), search = ref(""), filter = ref("");
const drawer = ref(""), error = ref(""), formError = ref(""), busy = ref(false), loading = ref(true);
const edit = ref<Capability>(), move = ref<Capability>(), moveTarget = ref("");
const form = ref<Record<string, any>>({}), secret = ref<Record<string, Record<string, string>>>({ test: {}, prod: {} });
const sample = ref<Record<string, any>>({}), result = ref<any>(), preview = ref<Record<string, any>>(), file = ref<File>();
const environments = computed(() => [
  { key: "test", label: t("connector.envTest"), url: "base_url_test" },
  { key: "prod", label: t("connector.envProd"), url: "base_url_prod" },
] as const);
const filterTabs = computed(() => [
  ["", t("admin.all")],
  ["capture", t("connector.kindCapture")],
  ["action", t("connector.kindAction")],
] as const);
const matches = computed(() => directory.value.connectors.filter(s => (s.name + " " + s.slug).toLowerCase().includes(search.value.toLowerCase())));
const capabilities = computed(() => (system.value?.capabilities || []).filter(t => !filter.value || t.kind === filter.value));
const blanks = () => ({ name: "", slug: "", description: "", base_url_test: "", base_url_prod: "", credential_slot: "", hosts: "", fields: "", personalFields: "" });
const names = (v: string) => v.split(/[\s,，]+/).filter(Boolean);
function open(which: string) { formError.value = ""; drawer.value = which; }
function close() { if (!busy.value) { drawer.value = ""; secret.value = { test: {}, prod: {} }; } }
async function select(id: string) {
  selected.value = id; system.value = undefined; filter.value = ""; error.value = "";
  if (!id || id === "_ungrouped") return;
  try {
    const item = await request<System>(path(id));
    if (selected.value === id) system.value = item;
  } catch (e) { if (selected.value === id) error.value = String(e); }
}
async function refresh(id?: string) {
  const seq = ++fetchId;
  const params = new URLSearchParams({q:search.value,offset:String(page.value*20),limit:"20"});
  const list = await request<Directory>("/api/connectors?"+params);
  if (seq !== fetchId) return;
  directory.value = list;
  await select(id || list.connectors[0]?.id || (list.ungrouped.length ? "_ungrouped" : ""));
}
onMounted(async () => {
  try { await refresh(String(route.query.connector || "")); if (route.query.connector && system.value) config(system.value); } catch (e) { error.value = String(e); } finally { loading.value = false; }
});
watch(search, () => { if (page.value) page.value=0; else refresh().catch(e=>error.value=String(e)); });
watch(page, () => refresh().catch(e=>error.value=String(e)));
async function run(fn: () => Promise<void>, inDrawer = true) {
  if (busy.value) return;
  busy.value = true; formError.value = ""; error.value = "";
  try { await fn(); } catch (e) { (inDrawer ? formError : error).value = String(e); } finally { busy.value = false; }
}
function config(item?: System) {
  form.value = item ? { ...item, hosts: item.allowed_hosts.join(", "), fields: item.credential_fields.join(", "), personalFields: (item.personal_credential_fields || []).join(", ") } : blanks();
  secret.value = { test: {}, prod: {} }; open("system");
}
function saveSystem() {
  return run(async () => {
    const f = form.value;
    const saved = await request<System>(f.id ? path(f.id) : "/api/connectors", {
      method: f.id ? "PUT" : "POST", body: JSON.stringify({ slug: f.slug, name: f.name, description: f.description,
        base_url_test: f.base_url_test, base_url_prod: f.base_url_prod, allowed_hosts: names(f.hosts),
        credential_slot: f.credential_slot, credential_fields: names(f.fields), personal_credential_fields: names(f.personalFields) }),
    });
    form.value.id = saved.id;
    for (const env of environments.value) {
      const values = Object.fromEntries(Object.entries(secret.value[env.key]).filter(([k, v]) => v && saved.credential_fields.includes(k)));
      if (Object.keys(values).length) await request("/api/work/credentials/" + env.key + "/" + saved.credential_slot, { method: "PUT", body: JSON.stringify(values) });
    }
    secret.value = { test: {}, prod: {} }; drawer.value = ""; await refresh(saved.id);
  });
}
function editor(cap?: Capability) { move.value = undefined; edit.value = cap; open("cap"); }
function trial(cap: Capability) { edit.value = cap; sample.value = defaultValues(cap.param_schema); result.value = undefined; open("test"); }
async function afterSave(cap: Capability, test: boolean) {
  drawer.value = ""; move.value = undefined;
  await run(async () => { await refresh(selected.value); if (test) trial(cap); }, false);
}
function doTrial() {
  return run(async () => {
    result.value = undefined;
    try {
      result.value = await post<Record<string, any>>(path(selected.value, edit.value!.name) + "/test", { parameters: sample.value });
    } catch (err) {
      result.value = { request_preview: (err as { request_preview?: unknown[] }).request_preview || [] };
      throw err;
    }
    await refresh(selected.value);
  });
}
function remove(name?: string) {
  return run(async () => { await request(path(selected.value, name), { method: "DELETE" }); await refresh(name ? selected.value : undefined); }, false);
}
function inspectPack(confirm = false) {
  return run(async () => {
    if (!file.value) throw new Error(t("connector.errSelectPackage"));
    const data = new FormData(); data.append("file", file.value); data.append("confirm", String(confirm));
    const res = await request<Record<string, any>>("/api/connectors/import", { method: "POST", body: data });
    if (!confirm) preview.value = res;
    else { drawer.value = ""; await refresh(res.id); }
  });
}
function selectPack(event: Event) {
  file.value = (event.currentTarget as HTMLInputElement).files?.[0];
  preview.value = undefined;
  if (file.value) void inspectPack();
}
const moveSystems = ref<Pick<System, "id" | "name">[]>([]);
async function chooseDestination(tool: Capability) {
  try {
    const catalog = await request<Directory>("/api/connectors?catalog=1");
    moveSystems.value = catalog.connectors;
    move.value = tool;
    moveTarget.value = catalog.connectors[0]?.id || "";
    open("move");
  } catch (e) { error.value = String(e); }
}
async function startMove() {
  await select(moveTarget.value);
  if (!system.value || !move.value) return;
  const tool = move.value;
  edit.value = { ...tool, default_output_file: tool.default_output_file || (tool.kind === "capture" ? "snapshot.json" : "receipt.json"),
    param_schema: tool.param_schema.length ? tool.param_schema : (tool.spec.parameters || []).map((name: string) => ({ name, label: name, type: "string" })) };
  open("cap");
}
function health(s: System) {
  const missing = s.credential_fields.length && (!s.credentials.test.configured || !s.credentials.prod.configured);
  if (missing) return { label: t("connector.healthMissingCred"), color: "#a36618" };
  if (!s.verified_count) return { label: t("connector.healthUnverified"), color: "#817d76" };
  return { label: t("connector.healthVerified", { count: s.verified_count }), color: "#267247" };
}
function credentialText(s: System, env: string) {
  const info = s.credentials[env];
  return info.configured
    ? t("connector.credConfigured", { keys: info.keys.join(t("admin.listSep")) })
    : !s.credential_fields.length
      ? t("connector.credNotNeeded")
      : t("connector.credPending");
}
</script>
<template>
  <main class="page connectors-page"><header class="page-head"><div><h1>{{ t("connector.title") }}</h1><p>{{ t("connector.subtitle") }}</p></div></header>
    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <div class="directory">
      <aside class="card-block index"><div class="toolbar"><button class="btn primary sm" @click="config()">{{ t("connector.newBtn") }}</button><button class="btn sm" @click="file = undefined; preview = undefined; open('import')">{{ t("connector.importBtn") }}</button></div>
        <label class="field"><input v-model="search" type="search" :aria-label="t('connector.searchAria')" :placeholder="t('connector.searchPlaceholder')" /></label>
        <button v-for="s in matches" :key="s.id" class="system" :aria-pressed="selected === s.id" @click="select(s.id)">
          <span><strong>{{ s.name }} <small v-if="s.test_system" class="tag">{{ t("connector.testTag") }}</small></strong><small>{{ t("connector.capCount", { count: s.capability_count ?? 0 }) }}</small></span>
          <small class="muted"><span :title="health(s).label" :style="{color: health(s).color}">● {{ health(s).label }}</span></small>
        </button>
        <button v-if="directory.ungrouped.length" class="system" :aria-pressed="selected === '_ungrouped'" @click="select('_ungrouped')"><span>{{ t("connector.ungrouped") }} <small>{{ directory.ungrouped.length }}</small></span></button>
        <p v-if="search && !matches.length" class="muted">{{ t("connector.noMatch") }}</p>
        <div v-if="page || directory.more" class="toolbar"><button class="btn compact" :disabled="!page" @click="page--">{{ t("admin.prevPage") }}</button><span>{{ t("connector.totalCount", { count: directory.total ?? 0 }) }}</span><button class="btn compact" :disabled="!directory.more" @click="page++">{{ t("admin.nextPage") }}</button></div>
      </aside>
      <section v-if="selected === '_ungrouped'" class="card-block"><h2>{{ t("connector.ungrouped") }}</h2>
        <article v-for="tItem in directory.ungrouped" :key="tItem.name" class="item"><div><strong>{{ tItem.title }}</strong><small>{{ tItem.name }}</small></div>
          <button class="btn sm" @click="chooseDestination(tItem)">{{ t("connector.moveToConnector") }}</button></article>
      </section>
      <section v-else-if="system" class="card-block workspace">
        <header class="heading"><div><h2>{{ system.name }}</h2><p v-if="system.description">{{ system.description }}</p></div>
          <div class="toolbar"><button class="btn sm" @click="config(system)">{{ t("connector.editSystemCreds") }}</button>
            <details class="exports"><summary class="btn sm">{{ t("connector.exportBtn") }}</summary><div class="export-menu"><small>{{ t("connector.exportWarning") }}</small><a :href="path(system.id)+'/export'" download>{{ t("connector.exportJson") }}</a><a :href="path(system.id)+'/export?format=zip'" download>{{ t("connector.exportZip") }}</a></div></details>
            <ConfirmButton btn-class="btn ghost danger sm" :label="t('admin.delete')" :confirm-text="t('admin.confirmDelete')" :cancel-text="t('admin.cancel')" :message="t('connector.deleteSystemConfirm', { name: system.name })" @confirm="remove()" /></div>
        </header>
        <details class="env"><summary>{{ t("connector.envSummary", { count: system.allowed_hosts.length, test: credentialText(system, "test"), prod: credentialText(system, "prod") }) }}</summary>
          <p v-for="e in environments" :key="e.key">{{ t("connector.envUrlLabel", { env: e.label }) }}　{{ system[e.url] || t("connector.perCapConfig") }}</p><p>{{ t("connector.allowedHosts") }}　{{ system.allowed_hosts.join(t("admin.listSep")) || t("connector.notConfigured") }}</p></details>
        <div class="heading"><div class="tabs"><button v-for="entry in filterTabs" :key="entry[0]" class="tab" :class="{active: filter===entry[0]}" @click="filter=entry[0]">{{ entry[1] }}</button></div><button class="btn primary sm" @click="editor()">{{ t("connector.addCapBtn") }}</button></div>
        <article v-for="cap in capabilities" :key="cap.name" class="item"><div><strong>{{ cap.title }}</strong><small>{{ t("connector.capMeta", { kind: cap.kind === "capture" ? t("connector.kindCapture") : t("connector.kindAction"), driver: drivers[cap.driver] || cap.driver, count: cap.param_schema.length }) }}</small>
          <small :class="cap.verified_at ? 'verified' : 'muted'">{{ cap.verified_at ? t("connector.verified") : t("connector.unverified") }}</small></div>
          <div class="toolbar"><button class="btn soft sm" @click="trial(cap)">{{ t("connector.testBtn") }}</button><button class="btn ghost sm" @click="editor(cap)">{{ t("admin.edit") }}</button><ConfirmButton :label="t('admin.delete')" :confirm-text="t('admin.confirmDelete')" :cancel-text="t('admin.cancel')" :message="t('connector.deleteCapConfirm', { title: cap.title })" @confirm="remove(cap.name)" /></div></article>
        <p v-if="!capabilities.length" class="muted empty">{{ filter === "action" ? t("connector.emptyCapsAction") : filter === "capture" ? t("connector.emptyCapsCapture") : t("connector.emptyCapsAll") }}</p>
      </section>
      <section v-else class="card-block empty"><p>{{ loading ? t("connector.loadingSystems") : selected ? t("connector.loadingConnector") : t("connector.emptyGuide") }}</p></section>
    </div>
    <DetailDrawer v-if="drawer==='system'" :title="form.id ? t('connector.editSystemCreds') : t('connector.newSystemTitle')" @close="close">
      <label class="field">{{ t("connector.fieldName") }}<input v-model="form.name" :placeholder="t('connector.fieldNamePlaceholder')" /></label><label class="field">{{ t("connector.fieldSlug") }}<input v-model="form.slug" :disabled="!!form.id" :placeholder="t('connector.fieldSlugPlaceholder')" /></label>
      <label class="field">{{ t("connector.fieldDesc") }}<input v-model="form.description" /></label>
      <label v-for="env in environments" :key="env.key" class="field">{{ t("connector.fieldBaseUrl", { env: env.label }) }}<input v-model="form['base_url_'+env.key]" placeholder="https://api.example.com" /></label>
      <label class="field">{{ t("connector.fieldHosts") }}<input v-model="form.hosts" :placeholder="t('connector.fieldHostsPlaceholder')" /></label>
      <label class="field">{{ t("connector.fieldCredSlot") }}<input v-model="form.credential_slot" :placeholder="form.slug || t('connector.fieldCredSlotPlaceholder')" /></label>
      <label class="field">{{ t("connector.fieldSharedCreds") }}<input v-model="form.fields" :placeholder="t('connector.fieldSharedCredsPlaceholder')" /></label>
      <label v-if="directory.personal_credentials" class="field">{{ t("connector.fieldPersonalCreds") }}<input v-model="form.personalFields" :placeholder="t('connector.fieldPersonalCredsPlaceholder')" /><small class="muted">{{ t("connector.fieldPersonalCredsHint") }}</small></label>
      <fieldset v-for="env in environments" v-show="names(form.fields).length" :key="env.key"><legend>{{ t("connector.envCredLegend", { env: env.label }) }}</legend>
        <label v-for="key in names(form.fields)" :key="key" class="field">{{ key }}<input v-model="secret[env.key][key]" type="password" autocomplete="new-password" :placeholder="form.credentials?.[env.key]?.keys.includes(key) ? t('connector.credPlaceholderSet') : t('connector.credPlaceholderEmpty')" /></label></fieldset>
      <template #footer><p v-if="formError" class="error" role="alert">{{ formError }}</p><button class="btn primary" :disabled="busy" @click="saveSystem">{{ t("connector.saveConfig") }}</button></template>
    </DetailDrawer>
    <CapabilityEditor v-if="drawer==='cap' && system" :system="system" :existing="edit" :move-from="move?.name" @saved="afterSave" @close="close" />
    <DetailDrawer v-if="drawer==='test' && edit" :title="t('connector.testDrawerTitle', { title: edit.title })" :subtitle="t('connector.testEnvSubtitle')" @close="close">
      <label v-for="f in edit.param_schema" :key="f.name" class="field">{{ f.label }}{{ f.required ? ' *' : '' }}<small v-if="f.description" class="muted">{{ f.description }}</small><ParameterInput v-model="sample[f.name]" :field="f" /></label>
      <p v-if="!edit.param_schema.length" class="muted">{{ t("connector.noParamsHint") }}</p>
      <template v-if="result"><RequestPreview :requests="result.request_preview" /><template v-if="result.result"><h3>{{ t("connector.testReceiptTitle") }}</h3><pre>{{ JSON.stringify(result.result.receipt || result.result, null, 2) }}</pre></template></template>
      <template #footer><p v-if="formError" class="error" role="alert">{{ formError }}</p><button class="btn primary" :disabled="busy" @click="doTrial">{{ busy ? t("connector.testingBtn") : t("connector.runTestBtn") }}</button></template>
    </DetailDrawer>
    <DetailDrawer v-if="drawer==='import'" :title="t('connector.importTitle')" @close="close">
      <label class="btn file-choice">{{ t("connector.choosePack") }}<input type="file" accept=".json,.zip" @change="selectPack" /></label><small v-if="file">{{ file.name }}</small>
      <template v-if="preview"><h3>{{ preview.connector.name }}</h3><p>{{ preview.connector.description }}</p><p>{{ t("connector.requiredCreds") }}　{{ preview.connector.credential_fields.join(t("admin.listSep")) || t("admin.none") }}</p>
        <article v-for="cap in preview.capabilities" :key="cap.name" class="item"><strong>{{ cap.title }}</strong><small>{{ drivers[cap.driver] || cap.driver }} · {{ cap.kind === "capture" ? t("connector.kindCapture") : t("connector.kindAction") }}</small></article></template>
      <template #footer><p v-if="formError" class="error">{{ formError }}</p><button class="btn primary" :disabled="!preview || busy" @click="inspectPack(true)">{{ t("connector.confirmImport") }}</button></template>
    </DetailDrawer>
    <DetailDrawer v-if="drawer==='move'" :title="t('connector.moveTitle')" @close="close"><label class="field">{{ t("connector.moveFieldLabel") }}<select v-model="moveTarget"><option v-for="s in moveSystems" :key="s.id" :value="s.id">{{s.name}}</option></select></label>
      <template #footer><button class="btn primary" @click="startMove">{{ t("connector.reviewCapConfig") }}</button></template></DetailDrawer>
  </main>
</template>
<style scoped>
.connectors-page { max-width: 1250px; } .directory { display: grid; grid-template-columns: minmax(205px,27%) minmax(0,1fr); gap: 18px; align-items: start; }
.index { padding: 14px; } .system { display: grid; gap: 5px; width: 100%; padding: 12px; border: 0; background: transparent; text-align: left; color: var(--ink); border-radius: 8px; }
.system[aria-pressed=true] { background: var(--wash,#f2ece1); } .system span,.heading,.item { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.item,.heading { flex-wrap: wrap; } .item { padding: 16px 0; border-bottom: 1px solid var(--line); } .item:last-child { border: 0; } .item small { display: block; color: var(--muted); margin-top: 4px; }
.item .verified { color: var(--green,#246d49); } .heading h2 { margin: 2px 0; } .env { margin: 16px 0 24px; padding: 10px 12px; background: var(--wash,#f6f2eb); border-radius: 7px; font-size: 13px; }
.exports { position: relative; } .exports small { display:block; max-width: 16rem; margin-block: 8px; color: var(--muted); } .exports a { display:block; white-space:nowrap; } summary { cursor:pointer; } .empty { padding: 24px; } fieldset { margin: 14px 0; border:1px solid var(--line); border-radius:8px; }
pre { white-space:pre-wrap; overflow-wrap:anywhere; } @media(max-width:800px) { .directory { grid-template-columns:1fr; } .index { max-height: 38vh; overflow:auto; } }
.directory > .card-block { margin: 0; min-width: 0; } .index { max-height: min(60dvh, 690px); overflow-y: auto; overscroll-behavior: contain; } @media(max-width:800px) { .index { max-height: 38dvh; } }
.exports summary { list-style: none; } .exports summary::-webkit-details-marker { display: none; }
.export-menu { position: absolute; right: 0; z-index: 4; width: min(220px,75vw); padding: 12px; background: var(--card); border: 1px solid var(--line); border-radius: 10px; box-shadow: 0 6px 24px #3028171a; }
.export-menu a { padding: 5px 0; }
</style>
