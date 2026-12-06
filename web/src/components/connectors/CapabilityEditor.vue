<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { request } from "../../api";
import { post } from "../../workApi";
import { drivers, httpFromCurl, paramTypes, path, type Capability, type System } from "../../connectors";
import { t } from "../../i18n";
import DetailDrawer from "../DetailDrawer.vue";
import ParameterInput from "./ParameterInput.vue";

const props = defineProps<{ system: System; existing?: Capability; moveFrom?: string }>();
const emit = defineEmits<{ close: []; saved: [cap: Capability, trial: boolean] }>();
const original = props.existing;
const draft = ref<Capability>(original ? JSON.parse(JSON.stringify(original)) : {
  name: "", title: "", description: "", kind: "capture", driver: "http_declarative", default_output_file: "snapshot.json", param_schema: [], spec: {},
});
draft.value.name = props.moveFrom ? original!.name.split(".").pop()! : draft.value.name.replace(props.system.slug + ".", "");
const spec = draft.value.spec;
const phase = computed(() => draft.value.kind === "capture" ? "capture" : "execute");
const endpoint = ref(spec.endpoint || spec.test?.[phase.value] || "");
const method = ref(spec.method || (draft.value.kind === "capture" ? "GET" : "POST"));
const headers = ref(JSON.stringify(spec.headers || {}, null, 2));
const body = ref(spec.body_template === undefined ? "" : JSON.stringify(spec.body_template, null, 2));
const source = ref(spec.source || "");
const service = ref(spec.service || ""), tool = ref(spec[phase.value] || "");
const testService = ref(spec.test_service || "");
const argMap = ref<Record<string, any>>({ ...spec.mcp_arg_map });
const catalog = ref<Record<string, any>[]>([]);
const available = computed(() => catalog.value.filter(t => draft.value.kind === "action" || t.readonly));
const services = computed(() => [...new Set(available.value.map(t => String(t.service)))]);
const native = computed(() => available.value.find(t => t.service === service.value && t.name === tool.value)?.input_schema?.properties || {});
const error = ref(""), busy = ref(false), curl = ref(""), curlNotes = ref("");
const mapModes = ref<Record<string, string>>({});
for (const [k, v] of Object.entries(argMap.value)) mapModes.value[k] = typeof v === "string" && /^\$\{[^}]+\}$/.test(v) ? "field" : "const";
onMounted(async () => {
  try { catalog.value = await request("/api/connectors/catalog/mcp-tools"); }
  catch (e) { error.value = String(e); }
});
watch(() => draft.value.kind, (kind, old) => {
  if (!original && draft.value.default_output_file === (old === "capture" ? "snapshot.json" : "receipt.json")) {
    draft.value.default_output_file = kind === "capture" ? "snapshot.json" : "receipt.json";
    method.value = kind === "capture" ? "GET" : "POST";
  }
});
function addParam() {
  draft.value.param_schema.push({ name: "", label: "", description: "", type: "string", required: true });
}
async function parseCurl() {
  error.value = ""; busy.value = true;
  try {
    const parsed = await post<Record<string, any>>("/api/connectors/catalog/parse-curl", { curl: curl.value, kind: draft.value.kind });
    const result = httpFromCurl(parsed, props.system, draft.value.kind);
    endpoint.value = result.spec.endpoint;
    method.value = result.spec.method;
    headers.value = JSON.stringify(result.spec.headers, null, 2);
    draft.value.param_schema = result.fields;
    body.value = result.spec.body_template === undefined ? "" : JSON.stringify(result.spec.body_template, null, 2);
    curlNotes.value = [...parsed.warnings, ...(parsed.detected_secret_keys.length ? [t("connector.curlSecretHint", { keys: parsed.detected_secret_keys.join(t("admin.listSep")) })] : [])].join(" ");
    curl.value = "";
  } catch (e) { error.value = String(e); } finally { busy.value = false; }
}
function changeMap(key: string, mode: string) {
  mapModes.value[key] = mode;
  if (mode === "field") argMap.value[key] = draft.value.param_schema[0] ? "${" + draft.value.param_schema[0].name + "}" : "";
  else if (mode === "const") argMap.value[key] = "";
  else delete argMap.value[key];
}
function constant(key: string, value: string) {
  try { argMap.value[key] = JSON.parse(value); } catch { argMap.value[key] = value; }
}
async function save(trial: boolean) {
  error.value = ""; busy.value = true;
  try {
    const cap = draft.value;
    let implementation: Record<string, any> = original?.driver === cap.driver ? { ...spec } : {};
    if (cap.driver === "http_declarative") {
      Object.assign(implementation, { method: method.value, headers: JSON.parse(headers.value || "{}") });
      if (spec.endpoint || !original || endpoint.value !== spec.test?.[phase.value]) implementation.endpoint = endpoint.value;
      if (body.value.trim()) implementation.body_template = JSON.parse(body.value); else delete implementation.body_template;
    } else if (cap.driver === "python_isolated") implementation.source = source.value;
    else {
      if (!tool.value || !service.value) throw new Error(t("connector.errSelectMcpTool"));
      Object.assign(implementation, { service: service.value, [phase.value]: tool.value, mcp_arg_map: argMap.value });
      if (testService.value) implementation.test_service = testService.value; else delete implementation.test_service;
    }
    const saved = await post<Capability>(path(props.system.id) + "/capabilities", { ...cap, spec: implementation, move_from: props.moveFrom, create_only: !original });
    emit("saved", saved, trial);
  } catch (e) { error.value = e instanceof SyntaxError ? t("connector.errInvalidJson") : String(e); }
  finally { busy.value = false; }
}
</script>
<template>
  <DetailDrawer :title="moveFrom ? t('connector.moveToConnector') : original ? t('connector.editCapTitle') : t('connector.newCapTitle')" :subtitle="system.name" wide @close="emit('close')">
    <div class="pair">
      <label class="field">{{ t("connector.capName") }}<input v-model="draft.title" :placeholder="t('connector.capNamePlaceholder')" /></label>
      <label class="field">{{ t("connector.fieldSlug") }}<input v-model="draft.name" :disabled="!!original && !moveFrom" :placeholder="t('connector.capSlugPlaceholder')" /></label>
      <label class="field">{{ t("connector.invokeMode") }}<select v-model="draft.kind"><option value="capture">{{ t("connector.kindCapture") }}</option><option value="action">{{ t("connector.kindAction") }}</option></select></label>
      <label class="field">{{ t("connector.defaultOutputFile") }}<input v-model="draft.default_output_file" /></label>
    </div>
    <label class="field">{{ t("connector.fieldDesc") }}<input v-model="draft.description" /></label>
    <section><div class="toolbar"><h3>{{ t("connector.businessParams") }}</h3><button class="btn sm" @click="addParam">{{ t("connector.addParam") }}</button></div>
      <div v-for="(f, i) in draft.param_schema" :key="i" class="parameter">
        <div class="pair">
          <label class="field">{{ t("connector.paramKey") }}<input v-model="f.name" placeholder="amount" /></label>
          <label class="field">{{ t("connector.paramLabel") }}<input v-model="f.label" :placeholder="t('connector.paramLabelPlaceholder')" /></label>
          <label class="field">{{ t("connector.paramType") }}<select v-model="f.type" @change="delete f.default"><option v-for="(label, pType) in paramTypes()" :key="pType" :value="pType">{{ label }}</option></select></label>
          <label class="field">{{ t("connector.paramDefault") }}<ParameterInput v-model="f.default" :field="f" /></label>
        </div>
        <label class="field">{{ t("connector.paramDescForHandler") }}<input v-model="f.description" /></label>
        <div class="toolbar"><label><input v-model="f.required" type="checkbox" /> {{ t("connector.required") }}</label><button class="btn ghost sm" @click="draft.param_schema.splice(i, 1)">{{ t("connector.removeParam") }}</button></div>
      </div>
    </section>
    <section><h3>{{ t("connector.interfaceImpl") }}</h3><div class="tabs"><button v-for="(label, d) in drivers" :key="d" class="tab" :class="{active: draft.driver === d}" @click="draft.driver = String(d)">{{ label }}</button></div>
      <template v-if="draft.driver === 'http_declarative'">
        <details><summary>{{ t("connector.fillFromCurl") }}</summary><label class="field">{{ t("connector.curlCommand") }}<textarea v-model="curl" rows="3" /></label><button class="btn sm" :disabled="busy" @click="parseCurl">{{ t("connector.parseCommand") }}</button><p class="muted">{{ curlNotes }}</p></details>
        <div class="pair"><label class="field">{{ t("connector.httpMethod") }}<select v-model="method"><option v-for="m in ['GET','POST','PUT','PATCH','DELETE']" :key="m">{{ m }}</option></select></label>
          <label class="field">{{ t("connector.endpointLabel") }}<input v-model="endpoint" placeholder="/v1/payables" /></label></div>
        <label class="field">{{ t("connector.headersLabel") }}<textarea v-model="headers" rows="2" spellcheck="false" /></label>
        <label class="field">{{ t("connector.bodyTemplateLabel") }}<textarea v-model="body" rows="3" placeholder='{"amount": "${amount}"}' spellcheck="false" /></label>
      </template>
      <label v-else-if="draft.driver === 'python_isolated'" class="field">{{ t("connector.pythonScript") }}<textarea v-model="source" rows="9" spellcheck="false" :placeholder="'def ' + phase + '(payload, ctx):\n    ...'" /><small>{{ t("connector.pythonScriptHint") }}</small></label>
      <template v-else>
        <div class="pair"><label class="field">{{ t("connector.mcpService") }}<select v-model="service" @change="tool = ''; testService = ''; argMap = {}; mapModes = {}"><option value="">{{ t("connector.selectService") }}</option><option v-for="s in services" :key="s">{{ s }}</option></select></label>
          <label class="field">{{ t("connector.mcpTool") }}<select v-model="tool" @change="argMap = {}; mapModes = {}"><option value="">{{ t("connector.selectTool") }}</option><option v-for="item in available.filter(item => item.service === service)" :key="item.name">{{ item.name }}</option></select></label></div>
        <label v-if="tool" class="field">{{ t("connector.testMcpService") }}<select v-model="testService"><option value="">{{ t("connector.currentServiceTestCred") }}</option><option v-for="item in available.filter(item => item.name === tool && item.service !== service)" :key="item.service" :value="item.service">{{ item.service }}</option></select></label>
        <div v-for="(property, key) in native" :key="key" class="parameter"><strong>{{ key }}</strong><small class="muted"> {{ property.description }}</small>
          <div class="pair"><label class="field">{{ t("connector.argSource") }}<select :value="mapModes[key] || ''" @change="changeMap(String(key), ($event.currentTarget as HTMLSelectElement).value)"><option value="">{{ t("connector.omit") }}</option><option value="field">{{ t("connector.businessParams") }}</option><option value="const">{{ t("connector.constValue") }}</option></select></label>
            <label v-if="mapModes[key] === 'field'" class="field">{{ t("connector.businessParams") }}<select v-model="argMap[key]"><option v-for="f in draft.param_schema" :key="f.name" :value="'${'+f.name+'}'">{{ f.label || f.name }}</option></select></label>
            <label v-if="mapModes[key] === 'const'" class="field">{{ t("connector.constValue") }}<input :value="typeof argMap[key] === 'string' ? argMap[key] : JSON.stringify(argMap[key])" @change="constant(String(key), ($event.currentTarget as HTMLInputElement).value)" /></label></div>
        </div>
      </template>
    </section>
    <template #footer><p v-if="error" role="alert" class="error">{{ error }}</p><div class="toolbar"><button class="btn" :disabled="busy" @click="save(false)">{{ t("admin.save") }}</button><button class="btn primary" :disabled="busy" @click="save(true)">{{ t("connector.saveAndTest") }}</button></div></template>
  </DetailDrawer>
</template>
<style scoped>
section { margin-top: 24px; } h3 { margin: 0; } details { margin: 14px 0; }
.pair { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(210px,100%),1fr)); gap: 0 14px; }
.parameter { margin: 12px 0; padding: 12px; border: 1px solid var(--line); border-radius: 10px; }
.parameter .toolbar { justify-content: space-between; }
</style>
