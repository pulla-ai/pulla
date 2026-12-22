<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { request } from "../../api";
import { httpFromCurl, path, type Capability, type ConnectorBindingChange, type Directory, type System } from "../../connectors";
import { t } from "../../i18n";
import { post } from "../../workApi";
import ConnectorBinding from "../connectors/ConnectorBinding.vue";

type Config = Record<string, any>;
const props = defineProps<{ manage: boolean; tid: string; lamp: Config; editingCap?: Config | null; priorSlots: Config[]; openingFields: Config[];
  persist: (change: ConnectorBindingChange & { title?: string }) => Promise<boolean> }>();
const emit = defineEmits<{ close: []; finished: [message: string]; mention: [text: string]; tested: []; busy: [value: boolean] }>();
const tab = ref<"catalog" | "quick">("catalog");
const systems = ref<System[]>([]), cid = ref(""), title = ref(""), input = ref("");
const kind = ref<Capability["kind"]>("capture");
const busy = ref(false), error = ref("");
const catalogBusy = ref(false);
watch(() => busy.value || catalogBusy.value, v => emit("busy", v), {flush:"sync"});
const created = ref<Capability>();
onMounted(async () => {
  if (!props.manage) return;
  try {
    const data = await request<Directory>("/api/connectors?catalog=1");
    systems.value = data.connectors;
    const targetTool = props.editingCap?.connector_tool || "";
    cid.value = data.connectors.find(s => targetTool.startsWith(s.slug + "."))?.id || data.connectors[0]?.id || "";
  } catch (e) { error.value = e instanceof Error ? e.message : String(e); }
});
async function save() {
  if (busy.value || !props.manage) return;
  busy.value = true; error.value = "";
  try {
    if (!created.value) {
      const system = systems.value.find(s => s.id === cid.value);
      if (!system || !title.value.trim()) throw new Error(t("studio.tool.selectSystemAndTitle"));
      const raw = input.value.trim();
      const parsed = /^curl\s/.test(raw) ? await post<Config>("/api/connectors/catalog/parse-curl", {curl: raw, kind: kind.value}) : null;
      const short = /^(?:(GET|POST|PUT|PATCH|DELETE|HEAD)\s+)?(https?:\/\/\S+|\/\S*)$/i.exec(raw);
      if (!parsed && !short) throw new Error(t("studio.tool.curlOrEndpointRequired"));
      const http = parsed ? httpFromCurl(parsed, await request<System>(path(system.id)), kind.value) : { fields: [], spec: {
        method: short![1]?.toUpperCase() || (kind.value === "action" ? "POST" : "GET"), endpoint: short![2],
      }};
      const name = "api_" + crypto.getRandomValues(new Uint32Array(1))[0].toString(16).padStart(8, "0");
      created.value = await post<Capability>(path(cid.value) + "/capabilities", {
        name, title: title.value.trim(), kind: kind.value, driver: "http_declarative", param_schema: http.fields,
        default_output_file: kind.value === "capture" ? "snapshot.json" : "receipt.json",
        spec: { ...http.spec, ...(kind.value === "action" ? { sync_receipt: true } : {}) }, create_only: true,
      });
      input.value = "";
    }
    const cap = created.value;
    const bindings = Object.fromEntries(cap.param_schema.map(f => [f.name, {from: "proposal"}]));
    const compiled = await post<Config>(path(cid.value, cap.name) + "/binding", {input_bindings: bindings});
    const capHandler = props.editingCap?.handler || ("connector." + props.lamp.id + (props.lamp.capabilities?.length ? "." + cap.name.split(".").pop() : ""));
    if (!await props.persist({name: capHandler, spec: compiled.spec, output: compiled.default_output_file, title: cap.title}))
      throw new Error(t("studio.tool.draftSaveFailed"));
    emit("finished", t("studio.tool.createdAndBound", { title: cap.title }));
  } catch (e) { error.value = (created.value ? t("studio.tool.savedToConnectorsPrefix") : "") + (e instanceof Error ? e.message : String(e)); }
  finally { busy.value = false; }
}
</script>
<template>
  <nav class="forge-tabs" :aria-label="t('studio.tool.tabsAria')">
    <button class="btn sm" :aria-pressed="tab === 'catalog'" :disabled="busy || catalogBusy" @click="tab = 'catalog'">{{ t("studio.tool.tabCatalog") }}</button>
    <button class="btn sm" :aria-pressed="tab === 'quick'" :disabled="busy || catalogBusy" @click="tab = 'quick'">{{ t("studio.tool.tabQuick") }}</button>
  </nav>
  <ConnectorBinding v-if="tab === 'catalog'" v-bind="props" @busy="catalogBusy = $event" @close="emit('close')" @finished="emit('finished', $event)" @tested="emit('tested')" />
  <template v-else>
    <div class="modal-body quick-body">
      <section>
        <h4>{{ t("studio.tool.askAssistantTitle") }}</h4>
        <p class="hint">{{ t("studio.tool.askAssistantHint", { label: lamp.label }) }}</p>
        <button class="btn sm" :disabled="busy" @click="emit('mention', t('studio.tool.askAssistantPrompt', { label: lamp.label, id: lamp.id }))">{{ t("studio.tool.sendToChatBtn") }}</button>
      </section>
      <fieldset v-if="manage" :disabled="busy || !!created">
        <h4>{{ t("studio.tool.quickHttpTitle") }}</h4>
        <label class="field">{{ t("studio.tool.systemLabel") }}<select v-model="cid"><option v-for="s in systems" :key="s.id" :value="s.id">{{ s.name }}{{ s.test_system ? t("studio.tool.testSuffix") : "" }}</option></select></label>
        <label class="field">{{ t("studio.tool.capNameLabel") }}<input v-model="title" :placeholder="t('studio.tool.capNamePlaceholder')" /></label>
        <label class="field">{{ t("studio.tool.modeLabel") }}<select v-model="kind"><option value="capture">{{ t("studio.tool.modeCapture") }}</option><option value="action">{{ t("studio.tool.modeAction") }}</option></select></label>
        <label class="field">{{ t("studio.tool.curlInputLabel") }}<textarea v-model="input" rows="3" placeholder="GET /orders" /></label>
      </fieldset>
      <RouterLink v-if="manage" to="/admin/connectors">{{ t("studio.tool.manageConnectorsLink") }}</RouterLink>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
    </div>
    <footer class="modal-foot">
      <button class="btn" :disabled="busy" @click="emit('close')">{{ t("studio.common.cancel") }}</button>
      <button v-if="manage" class="btn primary" :disabled="busy || !cid || !title.trim() || (!input.trim() && !created)" @click="save">{{ busy ? t("studio.tool.saving") : created ? t("studio.tool.retryBind") : t("studio.tool.createAndBind") }}</button>
    </footer>
  </template>
</template>
<style scoped>
.forge-tabs { display: flex; flex: none; gap: 8px; padding: 12px 20px; border-bottom: 1px solid var(--line); }
.forge-tabs [aria-pressed="true"] { background: var(--ink); color: white; }
.quick-body { display: grid; gap: 18px; }
.quick-body h4 { margin: 0 0 8px; }
.quick-body fieldset { margin: 0; padding: 16px 0 0; border: 0; border-top: 1px solid var(--line); min-width: 0; }
</style>
