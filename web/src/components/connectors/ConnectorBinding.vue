<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { request } from "../../api";
import { post } from "../../workApi";
import { defaultValues, paramTypeLabel, path, type Capability, type ConnectorBindingChange, type Directory, type System } from "../../connectors";
import { t } from "../../i18n";
import ParameterInput from "./ParameterInput.vue";
type Config = Record<string, any>;
const props = defineProps<{ manage: boolean; tid: string; lamp: Config; editingCap?: Config | null; priorSlots: Config[]; openingFields: Config[];
  persist: (change: ConnectorBindingChange & { title?: string }) => Promise<boolean> }>();
const emit = defineEmits<{ tested: []; busy: [value: boolean]; close: []; finished: [message: string] }>();
const systems = ref<System[]>([]), active = ref(""), tools = ref<Capability[]>([]), chosen = ref<Capability>();
const mappings = ref<Record<string, Config>>({}), samples = ref<Config>({}), result = ref<any>();
const error = ref(""), note = ref(""), busy = ref(false);
watch(busy, v => emit("busy", v), {flush:"sync"});
const loading = ref(false);
const before = computed(() => new Map(props.priorSlots.map(s => [s.id, s])));
async function loadSystem(cid: string) {
  active.value = cid; chosen.value = undefined; tools.value = []; error.value = ""; result.value = undefined; note.value = "";
  loading.value = !!cid;
  if (!cid) return;
  try {
    const data = await request<System>(path(cid));
    if (active.value !== cid) return;
    tools.value = data.capabilities;
    const targetTool = props.editingCap?.connector_tool || "";
    const existing = targetTool ? tools.value.find(t => t.name === targetTool) : undefined;
    if (existing) choose(existing);
  } catch (e) { if (active.value === cid) error.value = String(e); }
  finally { if (active.value === cid) loading.value = false; }
}
function choose(t: Capability) {
  chosen.value = t; error.value = ""; note.value = ""; result.value = undefined;
  const saved = props.editingCap?.connector_tool === t.name ? props.editingCap.input_bindings || {} : {};
  mappings.value = Object.fromEntries(t.param_schema.map(f => [f.name, { ...(saved[f.name] || { from: "proposal" }) }]));
  samples.value = defaultValues(t.param_schema);
}
function source(name: string, from: string) {
  const f = chosen.value!.param_schema.find(p => p.name === name)!;
  mappings.value[name] = from === "scope" ? { from, key: props.openingFields[0]?.name || name } :
    from === "slot_files" ? { from, slot: props.priorSlots[0]?.id || "", filename: "" } :
    from === "const" ? { from, value: f.default } : { from };
}
onMounted(async () => {
  try {
    const data = await request<Directory>("/api/connectors?catalog=1"); systems.value = data.connectors;
    const targetTool = props.editingCap?.connector_tool || "";
    const cid = systems.value.find(s => targetTool.startsWith(s.slug + "."))?.id || systems.value[0]?.id;
    if (cid) await loadSystem(cid);
  } catch (e) { error.value = String(e); }
});
function trialSample() {
  const scope: Config = {}, proposal: Config = {}, slot_files: Config = {};
  for (const [name, rule] of Object.entries(mappings.value)) {
    const v = samples.value[name];
    if (rule.from === "proposal" && v != null) proposal[rule.key || name] = v;
    if (rule.from === "scope" && v != null) scope[rule.key || name] = v;
    if (rule.from === "slot_files" && v?.filename) {
      (slot_files[rule.slot] ||= {})[rule.filename || v.filename] = v;
    }
  }
  return { scope, proposal, slot_files };
}
async function bind(test: boolean) {
  if (busy.value || !chosen.value) return;
  error.value = ""; note.value = ""; result.value = undefined; busy.value = true;
  try {
    const cap = chosen.value;
    const compiled = await post<Config>(path(active.value, cap.name) + "/binding", { input_bindings: mappings.value });
    const hasOthers = (props.lamp.capabilities?.length || (props.lamp.handler ? 1 : 0)) > 0 && !props.editingCap;
    const short = cap.name.split(".").pop() || "cap";
    const name = props.editingCap?.handler || (hasOthers ? `connector.${props.lamp.id}.${short}` : `connector.${props.lamp.id}`);
    if (!await props.persist({ name, spec: compiled.spec, output: compiled.default_output_file, title: cap.title })) throw new Error(t("connector.errDraftSave"));
    note.value = t("connector.boundToStep");
    if (test) {
      const res = await post<Config>("/api/templates/" + props.tid + "/handlers/" + encodeURIComponent(name) + "/test", trialSample());
      result.value = res.result; note.value = t("connector.stepTestPassed"); emit("tested");
    }
    emit("finished", test ? t("connector.boundAndTested") : t("connector.boundTitle", { title: cap.title }));
  } catch (e) { error.value = String(e); } finally { busy.value = false; }
}
</script>
<template>
  <div class="modal-body">
  <div class="catalog">
    <section><h4>{{ t("connector.businessSystems") }}</h4><div class="choices">
      <button v-for="s in systems" :key="s.id" class="choice" :disabled="busy" :aria-pressed="active === s.id" @click="loadSystem(s.id)">{{ s.name }}<small v-if="s.test_system" class="tag">{{ t("connector.testTag") }}</small></button>
      <p v-if="!systems.length" class="muted">{{ t("connector.noSystems") }}</p>
    </div></section>
    <section><h4>{{ t("connector.systemCaps") }}</h4><div class="choices">
      <button v-for="cap in tools" :key="cap.name" class="choice" :disabled="busy" :aria-pressed="cap.name === chosen?.name" @click="choose(cap)">
        <strong>{{ cap.title }}</strong><small>{{ cap.kind === "capture" ? t("connector.kindCapture") : t("connector.kindAction") }} · {{ cap.verified_at ? t("connector.verified") : t("connector.unverified") }}</small>
      </button>
      <p v-if="!tools.length" class="muted">{{ loading ? t("connector.loadingCaps") : t("connector.noAvailableCaps") }}</p>
    </div></section>
  </div>
  <template v-if="chosen"><h3>{{ chosen.title }}</h3><p v-if="chosen.description" class="muted">{{ chosen.description }}</p>
    <p class="muted">{{ t("connector.defaultOutputFile") }}　{{ chosen.default_output_file }}</p>
    <p v-if="!chosen.param_schema.length" class="hint">{{ t("connector.noParamsDirectBind") }}</p>
    <div v-for="f in chosen.param_schema" :key="f.name" class="rule">
      <strong>{{ f.label }}</strong><small> {{ f.name }} · {{ paramTypeLabel(f.type) }}{{ f.required ? " · " + t("connector.required") : "" }}</small><p v-if="f.description" class="muted">{{ f.description }}</p>
      <label class="field">{{ t("connector.paramSource") }}<select :value="mappings[f.name].from" @change="source(f.name, ($event.currentTarget as HTMLSelectElement).value)">
        <option value="proposal">{{ t("connector.sourceProposal") }}</option><option value="scope">{{ t("connector.sourceScope") }}</option><option v-if="['file','string'].includes(f.type) && priorSlots.length" value="slot_files">{{ t("connector.sourceSlotFiles") }}</option><option value="const">{{ t("connector.sourceConst") }}</option>
      </select></label>
      <label v-if="mappings[f.name].from === 'scope'" class="field">{{ t("connector.openingField") }}<input v-model="mappings[f.name].key" list="opening-source-names" /></label>
      <template v-if="mappings[f.name].from === 'slot_files'">
        <label class="field">{{ t("connector.priorStep") }}<select v-model="mappings[f.name].slot" @change="mappings[f.name].filename=''"><option v-for="s in priorSlots" :key="s.id" :value="s.id">{{ s.label }}</option></select></label>
        <label class="field">{{ t("connector.filename") }}<input v-model="mappings[f.name].filename" :list="'files-for-'+f.name" :placeholder="t('connector.filenamePlaceholder')" /><datalist :id="'files-for-'+f.name"><option v-for="n in (before.get(mappings[f.name].slot)?.expected_files || []).filter((x: string) => x.trim().toLowerCase() !== 'any_file')" :key="n" :value="n" /></datalist></label>
      </template>
      <label v-if="mappings[f.name].from==='const'" class="field">{{ t("connector.constValue") }}<ParameterInput v-model="mappings[f.name].value" :field="f" /></label>
      <label v-else-if="manage" class="field">{{ t("connector.testSample") }}<ParameterInput v-model="samples[f.name]" :field="mappings[f.name].from==='slot_files' ? {...f,type:'file'} : f" /></label>
    </div>
    <datalist id="opening-source-names"><option v-for="f in openingFields" :key="f.name" :value="f.name">{{ f.label }}</option></datalist>
  </template>
  <p v-if="error" class="error" role="alert">{{ error }}</p><p v-if="note" class="notice-bar">{{ note }}</p>
</div>
  <footer class="modal-foot binding-foot">
    <small>{{ chosen?.title || t("connector.selectCapPrompt") }}</small>
    <button class="btn sm" :disabled="busy" @click="emit('close')">{{ t("admin.cancel") }}</button>
    <button v-if="manage" class="btn sm" :disabled="busy || !chosen" @click="bind(true)">{{ t("connector.bindAndTest") }}</button>
    <button class="btn primary sm" :disabled="busy || !chosen" @click="bind(false)">{{ busy ? t("connector.processing") : t("connector.confirmBind") }}</button>
  </footer>
</template>
<style scoped>
.choices { max-height: 220px; overflow-y: auto; overscroll-behavior: contain; }
.binding-foot small { margin-right: auto; min-width: 0; overflow-wrap: anywhere; }
.catalog{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.6fr);gap:14px;} h4 { margin: 8px 0; }
.choice{display:flex;gap:8px;justify-content:space-between;align-items:center;width:100%;text-align:left;background:transparent;color:var(--ink);border:0;border-radius:6px;padding:9px;}
.choice[aria-pressed=true]{background:var(--wash,#f4eee2);} .choice:hover { background: var(--paper); } .choice { flex-wrap: wrap; } .choice small,.rule small{color:var(--muted);} .rule{border-top:1px solid var(--line);padding:12px 0;}
pre{white-space:pre-wrap;overflow-wrap:anywhere;} .toolbar{margin:12px 0;}
</style>
