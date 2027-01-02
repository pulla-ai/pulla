<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { request } from "../../api";
import { post } from "../../workApi";
import { drivers, httpFromCurl, paramTypes, path, type Capability, type System } from "../../connectors";
import { t } from "../../i18n";
import DetailDrawer from "../DetailDrawer.vue";
import ParameterInput from "./ParameterInput.vue";
import ConnectorSources from "./ConnectorSources.vue";
import ConfirmButton from "../ConfirmButton.vue";

const props = defineProps<{ system: System; existing?: Capability; seed?: Capability; moveFrom?: string }>();
const emit = defineEmits<{ close: []; saved: [cap: Capability, trial: boolean] }>();

const original = props.existing;
const draft = ref<Capability>(
  original || props.seed
    ? JSON.parse(JSON.stringify(original || props.seed))
    : {
        name: "",
        title: "",
        description: "",
        kind: "capture",
        driver: "http_declarative",
        default_output_file: "snapshot.json",
        param_schema: [],
        spec: {},
      },
);
draft.value.name = props.moveFrom
  ? original!.name.split(".").pop()!
  : draft.value.name.replace(props.system.slug + ".", "");

const spec = draft.value.spec;
const timeout = ref<number>(spec.timeout_seconds ?? 25);
const sourcesOpen = ref(false);
const input = ref<HTMLTextAreaElement>();
const headerBox = ref<HTMLTextAreaElement>();
const sourceBox = ref<HTMLTextAreaElement>();

const chips = computed<{ key: string; kind: "cred" | "param" }[]>(() => [
  ...[...(props.system.credential_fields || []), ...(props.system.personal_credential_fields || [])].map((k) => ({
    key: "cred." + k,
    kind: "cred" as const,
  })),
  ...draft.value.param_schema
    .map((f) => f.name.trim())
    .filter(Boolean)
    .map((k) => ({ key: k, kind: "param" as const })),
]);

function formatErr(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function insert(key: string, into: HTMLTextAreaElement | undefined) {
  const el = input.value?.isConnected ? input.value : into;
  if (!el) return;
  el.setRangeText("${" + key + "}", el.selectionStart, el.selectionEnd, "end");
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.focus();
}

const snippetKeys = ["json", "login", "hmac"] as const;
function snippet(id: (typeof snippetKeys)[number]) {
  const key = props.system.credential_fields[0] || "token";
  const lines =
    id === "login"
      ? [
          'login = ctx.http("POST", "/login", json={"token": "${cred.' + key + '}"})',
          'if not login["ok"]:',
          '    raise ValueError("Login failed")',
          'reply = ctx.http("GET", "/records", params=payload)',
        ]
      : id === "hmac"
        ? [
            'signature = ctx.hmac_sha256("' + key + '", str(payload.get("id", "")))',
            'reply = ctx.http("GET", "/records", params=payload, headers={"X-Signature": signature})',
          ]
        : ['reply = ctx.http("GET", "/records", params=payload)'];
  source.value =
    "def " +
    phase.value +
    "(payload, ctx):\n    " +
    lines
      .concat([
        'if not reply["ok"]:',
        '    raise ValueError("HTTP " + str(reply["status"]))',
        'return reply["data"]',
      ])
      .join("\n    ");
}

async function chooseTool(cap: Capability) {
  sourcesOpen.value = false;
  catalog.value = await request("/api/connectors/catalog/mcp-tools");
  draft.value.kind = cap.kind;
  await nextTick();
  if (!original) {
    draft.value.name = cap.name;
    draft.value.title = cap.title;
    draft.value.description = cap.description;
  }
  draft.value.param_schema = cap.param_schema;
  service.value = cap.spec.service;
  tool.value = cap.spec[phase.value];
  argMap.value = { ...cap.spec.mcp_arg_map };
  mapModes.value = Object.fromEntries(Object.keys(argMap.value).map((k) => [k, "field"]));
}

const phase = computed(() => (draft.value.kind === "capture" ? "capture" : "execute"));
const endpoint = ref(spec.endpoint || spec.test?.[phase.value] || "");
const syncReceipt = ref(spec.sync_receipt !== false);
const reconcileTest = ref<string>(spec.test?.reconcile || "");
const reconcileProd = ref<string>(spec.prod?.reconcile || "");
const reconcileMethod = ref<string>(spec.methods?.reconcile || "GET");
const reconcileTool = ref<string>(spec.reconcile || "");
const method = ref(spec.methods?.[phase.value] || spec.method || (draft.value.kind === "capture" ? "GET" : "POST"));
const headers = ref(JSON.stringify(spec.headers || {}, null, 2));
const body = ref(spec.body_template === undefined ? "" : JSON.stringify(spec.body_template, null, 2));
const source = ref(spec.source || "");
const service = ref(spec.service || "");
const tool = ref(spec[phase.value] || "");
const testService = ref(spec.test_service || "");
const argMap = ref<Record<string, any>>({ ...spec.mcp_arg_map });
const catalog = ref<Record<string, any>[]>([]);
const available = computed(() => catalog.value.filter((item) => draft.value.kind === "action" || item.readonly));
const services = computed(() => [...new Set(available.value.map((item) => String(item.service)))]);
const native = computed(
  () => available.value.find((item) => item.service === service.value && item.name === tool.value)?.input_schema?.properties || {},
);
const error = ref("");
const busy = ref(false);
const curl = ref("");
const curlNotes = ref("");
const mapModes = ref<Record<string, string>>({});
for (const [k, v] of Object.entries(argMap.value)) {
  mapModes.value[k] = typeof v === "string" && /^\$\{[^}]+\}$/.test(v) ? "field" : "const";
}

onMounted(async () => {
  try {
    catalog.value = await request("/api/connectors/catalog/mcp-tools");
  } catch (e) {
    error.value = formatErr(e);
  }
});

watch(
  () => draft.value.kind,
  (kind, old) => {
    if (!original && draft.value.default_output_file === (old === "capture" ? "snapshot.json" : "receipt.json")) {
      draft.value.default_output_file = kind === "capture" ? "snapshot.json" : "receipt.json";
      method.value = kind === "capture" ? "GET" : "POST";
    }
  },
);

function addParam() {
  draft.value.param_schema.push({ name: "", label: "", description: "", type: "string", required: true });
}

async function parseCurl() {
  error.value = "";
  busy.value = true;
  try {
    const parsed = await post<Record<string, any>>("/api/connectors/catalog/parse-curl", {
      curl: curl.value,
      kind: draft.value.kind,
    });
    const result = httpFromCurl(parsed, props.system, draft.value.kind);
    endpoint.value = result.spec.endpoint;
    method.value = result.spec.method;
    headers.value = JSON.stringify(result.spec.headers, null, 2);
    draft.value.param_schema = result.fields;
    body.value = result.spec.body_template === undefined ? "" : JSON.stringify(result.spec.body_template, null, 2);
    curlNotes.value = [
      ...parsed.warnings,
      ...(parsed.detected_secret_keys.length
        ? [t("connector.curlSecretHint", { keys: parsed.detected_secret_keys.join(t("admin.listSep")) })]
        : []),
    ].join(" ");
    curl.value = "";
  } catch (e) {
    error.value = formatErr(e);
  } finally {
    busy.value = false;
  }
}

function changeMap(key: string, mode: string) {
  mapModes.value[key] = mode;
  if (mode === "field") argMap.value[key] = draft.value.param_schema[0] ? "${" + draft.value.param_schema[0].name + "}" : "";
  else if (mode === "const") argMap.value[key] = "";
  else delete argMap.value[key];
}

function constant(key: string, value: string) {
  try {
    argMap.value[key] = JSON.parse(value);
  } catch {
    argMap.value[key] = value;
  }
}

async function save(trial: boolean) {
  error.value = "";
  busy.value = true;
  try {
    const cap = draft.value;
    const implementation: Record<string, any> = original?.driver === cap.driver ? { ...spec } : {};
    if (cap.kind === "action") implementation.sync_receipt = syncReceipt.value;
    else delete implementation.sync_receipt;
    if (cap.kind !== "action" || (syncReceipt.value && (spec.sync_receipt === false || (cap.driver === "mcp_sealed" && spec.service !== service.value)))) {
      delete implementation.reconcile;
      for (const key of ["test", "prod", "methods"]) {
        if (implementation[key]?.reconcile) {
          implementation[key] = { ...implementation[key] };
          delete implementation[key].reconcile;
        }
      }
    }
    if (cap.driver === "http_declarative") {
      if (implementation.methods?.[phase.value]) implementation.methods = { ...implementation.methods, [phase.value]: method.value };
      if (cap.kind === "action" && !syncReceipt.value) {
        if (!reconcileTest.value.trim()) throw new Error(t("connector.reconcileRequired"));
        const testPath = reconcileTest.value.trim();
        const prodPath = reconcileProd.value.trim() || (/^https?:/i.test(testPath) ? "" : testPath);
        implementation.test = { ...implementation.test, reconcile: testPath };
        implementation.prod = { ...implementation.prod, reconcile: prodPath };
        implementation.methods = { ...implementation.methods, reconcile: reconcileMethod.value };
      }
      Object.assign(implementation, { method: method.value, headers: JSON.parse(headers.value || "{}") });
      if (spec.endpoint || !original || endpoint.value !== spec.test?.[phase.value]) implementation.endpoint = endpoint.value;
      if (body.value.trim()) implementation.body_template = JSON.parse(body.value);
      else delete implementation.body_template;
    } else if (cap.driver === "python_isolated") {
      implementation.source = source.value;
    } else {
      if (!tool.value || !service.value) throw new Error(t("connector.errSelectMcpTool"));
      if (cap.kind === "action" && !syncReceipt.value) {
        if (!reconcileTool.value) throw new Error(t("connector.reconcileRequired"));
        implementation.reconcile = reconcileTool.value;
      }
      Object.assign(implementation, { service: service.value, [phase.value]: tool.value });
      if (Object.keys(argMap.value).length) implementation.mcp_arg_map = argMap.value;
      else delete implementation.mcp_arg_map;
      if (testService.value) implementation.test_service = testService.value;
      else delete implementation.test_service;
    }
    const rawTimeout = timeout.value as unknown;
    const secs = typeof rawTimeout === "number" ? rawTimeout : Number(rawTimeout);
    if (rawTimeout === "" || rawTimeout === null || rawTimeout === undefined || !Number.isInteger(secs) || secs < 5 || secs > 120) {
      throw new Error(t("connector.timeoutOutOfRange"));
    }
    implementation.timeout_seconds = secs;
    const saved = await post<Capability>(path(props.system.id) + "/capabilities", {
      ...cap,
      spec: implementation,
      move_from: props.moveFrom,
      create_only: !original,
      ...(original?.updated_at ? { expected_updated_at: original.updated_at } : {}),
    });
    emit("saved", saved, trial);
  } catch (e) {
    error.value = e instanceof SyntaxError ? t("connector.errInvalidJson") : formatErr(e);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <DetailDrawer
    :title="moveFrom ? t('connector.moveToConnector') : original ? t('connector.editCapTitle') : t('connector.newCapTitle')"
    :subtitle="system.name"
    wide
    @close="emit('close')"
  >
    <div class="pair">
      <label class="field">
        {{ t("connector.capName") }}
        <input v-model="draft.title" :placeholder="t('connector.capNamePlaceholder')" />
      </label>
      <label class="field">
        {{ t("connector.fieldSlug") }}
        <input v-model="draft.name" :disabled="!!original && !moveFrom" :placeholder="t('connector.capSlugPlaceholder')" />
      </label>
      <label class="field">
        {{ t("connector.invokeMode") }}
        <select v-model="draft.kind">
          <option value="capture">{{ t("connector.kindCapture") }}</option>
          <option value="action">{{ t("connector.kindAction") }}</option>
        </select>
      </label>
      <label class="field">
        {{ t("connector.defaultOutputFile") }}
        <input v-model="draft.default_output_file" />
      </label>
    </div>
    <div class="pair">
      <label class="field">
        {{ t("connector.fieldDesc") }}
        <input v-model="draft.description" />
      </label>
      <label class="field">
        {{ t("connector.author.timeout") }}
        <input v-model.number="timeout" type="number" min="5" max="120" step="1" />
      </label>
    </div>

    <section class="editor-section">
      <div class="section-head">
        <h3>{{ t("connector.businessParams") }}</h3>
        <button class="btn ghost compact" type="button" @click="addParam">{{ t("connector.addParam") }}</button>
      </div>
      <div v-for="(f, i) in draft.param_schema" :key="i" class="parameter">
        <div class="pair">
          <label class="field">
            {{ t("connector.paramKey") }}
            <input v-model="f.name" placeholder="amount" />
          </label>
          <label class="field">
            {{ t("connector.paramLabel") }}
            <input v-model="f.label" :placeholder="t('connector.paramLabelPlaceholder')" />
          </label>
          <label class="field">
            {{ t("connector.paramType") }}
            <select v-model="f.type" @change="delete f.default">
              <option v-for="(label, pType) in paramTypes()" :key="pType" :value="pType">{{ label }}</option>
            </select>
          </label>
          <label class="field">
            {{ t("connector.paramDefault") }}
            <ParameterInput v-model="f.default" :field="f" />
          </label>
        </div>
        <label class="field">
          {{ t("connector.paramDescForHandler") }}
          <input v-model="f.description" />
        </label>
        <div class="toolbar">
          <label class="check-row"><input v-model="f.required" type="checkbox" /> <span>{{ t("connector.required") }}</span></label>
          <button class="btn ghost compact" type="button" @click="draft.param_schema.splice(i, 1)">
            {{ t("connector.removeParam") }}
          </button>
        </div>
      </div>
    </section>

    <section class="editor-section">
      <div class="section-head">
        <h3>{{ t("connector.interfaceImpl") }}</h3>
        <div class="tabs">
          <button
            v-for="(label, d) in drivers"
            :key="d"
            type="button"
            class="tab"
            :class="{ active: draft.driver === d }"
            @click="draft.driver = String(d)"
          >
            {{ label }}
          </button>
        </div>
      </div>

      <label v-if="draft.kind === 'action'" class="field">
        {{ t("connector.receiptMode") }}
        <select v-model="syncReceipt">
          <option :value="true">{{ t("connector.receiptSync") }}</option>
          <option :value="false">{{ t("connector.receiptAsync") }}</option>
        </select>
      </label>
      <div v-if="draft.driver !== 'mcp_sealed' && chips.length" class="chips-bar">
        <span class="chips-label">{{ t("connector.author.inputs") }}</span>
        <button
          v-for="item in chips"
          :key="item.key"
          type="button"
          class="var-chip"
          :class="item.kind"
          @mousedown.prevent
          @click="insert(item.key, draft.driver === 'python_isolated' ? sourceBox : headerBox)"
        >
          {{ "${" + item.key + "}" }}
        </button>
      </div>

      <template v-if="draft.driver === 'http_declarative'">
        <details class="ref-card">
          <summary>{{ t("connector.fillFromCurl") }}</summary>
          <div class="ref-body">
            <label class="field">
              {{ t("connector.curlCommand") }}
              <textarea v-model="curl" rows="3" spellcheck="false" />
            </label>
            <div class="toolbar">
              <button class="btn sm" type="button" :disabled="busy || !curl.trim()" @click="parseCurl">
                {{ t("connector.parseCommand") }}
              </button>
              <span v-if="curlNotes" class="muted ref-note">{{ curlNotes }}</span>
            </div>
          </div>
        </details>

        <div class="pair">
          <label class="field">
            {{ t("connector.httpMethod") }}
            <select v-model="method">
              <option v-for="m in ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']" :key="m">{{ m }}</option>
            </select>
          </label>
          <label class="field">
            {{ t("connector.endpointLabel") }}
            <input v-model="endpoint" placeholder="/v1/payables" />
          </label>
        </div>
        <div v-if="draft.kind === 'action' && !syncReceipt" class="ref-card ref-stack">
          <label class="field">{{ t("connector.reconcileMethod") }}
            <select v-model="reconcileMethod"><option>GET</option><option>POST</option></select>
          </label>
          <div class="pair">
            <label class="field">{{ t("connector.reconcileTest") }}
              <input v-model.trim="reconcileTest" placeholder="/receipts/${request}" />
            </label>
            <label class="field">{{ t("connector.reconcileProd") }}
              <input v-model.trim="reconcileProd" :placeholder="t('connector.reconcileProdHint')" />
            </label>
          </div>
        </div>
        <label class="field">
          {{ t("connector.headersLabel") }}
          <textarea
            ref="headerBox"
            v-model="headers"
            rows="2"
            spellcheck="false"
            @focus="input = $event.target as HTMLTextAreaElement"
          />
        </label>
        <label class="field">
          {{ t("connector.bodyTemplateLabel") }}
          <textarea
            v-model="body"
            rows="3"
            placeholder='{"amount": "${amount}"}'
            spellcheck="false"
            @focus="input = $event.target as HTMLTextAreaElement"
          />
        </label>
      </template>

      <template v-else-if="draft.driver === 'python_isolated'">
        <details class="ref-card">
          <summary>{{ t("connector.author.help") }}</summary>
          <div class="ref-body">
            <div class="ctx-sigs">
              <code>def {{ phase }}(payload, ctx):</code>
              <code>ctx.http(method, url, *, headers, params, json, body, files, data, raw=False, use_credentials=True)</code>
              <span class="muted ctx-note">{{ t("connector.author.ctxHttp") }}</span>
              <code>ctx.sign(field, message, *, algo="hmac-sha256", encoding="hex")</code>
              <code>ctx.hmac_sha256(field, message)</code>
              <code>ctx.cache_get(key) · ctx.cache_set(key, value, ttl=600) · ctx.cache_delete(key)</code>
              <code>ctx.call_mcp(service, tool, arguments)</code>
              <code>ctx.slot_data(slot) · ctx.slot_files(slot) · ctx.read_slot_file(slot, filename)</code>
            </div>
            <p class="muted ref-note">{{ t("connector.author.ctxCred") }}</p>
            <div class="template-row">
              <span class="chips-label">{{ t("connector.author.templatesLabel") }}</span>
              <template v-for="key in snippetKeys" :key="key">
                <ConfirmButton
                  v-if="source.trim()"
                  btn-class="btn soft compact"
                  :danger="false"
                  :message="t('connector.author.overwrite')"
                  :label="t(`connector.author.${key}`)"
                  @confirm="snippet(key)"
                />
                <button v-else class="btn soft compact" type="button" @click="snippet(key)">
                  {{ t(`connector.author.${key}`) }}
                </button>
              </template>
            </div>
          </div>
        </details>

        <label class="field">
          {{ t("connector.pythonScript") }}
          <textarea
            ref="sourceBox"
            v-model="source"
            rows="10"
            class="code-area"
            spellcheck="false"
            :placeholder="'def ' + phase + '(payload, ctx):\n    ...'"
            @focus="input = $event.target as HTMLTextAreaElement"
          />
          <small class="muted">{{ t("connector.pythonScriptHint") }}</small>
          <small v-if="draft.kind === 'action' && !syncReceipt" class="muted">{{ t("connector.reconcileScript") }}</small>
        </label>
      </template>

      <template v-else>
        <div v-if="!available.length" class="mcp-empty-callout">
          <p class="muted">{{ t("connector.author.noMcpSourcesHint") }}</p>
          <button class="btn primary sm" type="button" @click="sourcesOpen = true">+ {{ t("connector.author.newSource") }}</button>
        </div>
        <div v-else class="mcp-top-action">
          <button class="btn ghost compact" type="button" @click="sourcesOpen = true">{{ t("connector.author.sources") }}</button>
        </div>

        <div class="pair">
          <label class="field">
            {{ t("connector.mcpService") }}
            <select
              v-model="service"
              @change="
                tool = '';
                testService = '';
                reconcileTool = '';
                argMap = {};
                mapModes = {};
              "
            >
              <option value="">{{ t("connector.selectService") }}</option>
              <option v-for="s in services" :key="s">{{ s }}</option>
            </select>
          </label>
          <label class="field">
            {{ t("connector.mcpTool") }}
            <select
              v-model="tool"
              @change="
                argMap = {};
                mapModes = {};
              "
            >
              <option value="">{{ t("connector.selectTool") }}</option>
              <option v-for="item in available.filter((item) => item.service === service)" :key="item.name">
                {{ item.name }}
              </option>
            </select>
          </label>
        </div>

        <label v-if="draft.kind === 'action' && !syncReceipt" class="field">
          {{ t("connector.reconcileTool") }}
          <select v-model="reconcileTool">
            <option value="">{{ t("connector.selectTool") }}</option>
            <option v-for="item in catalog.filter(i => i.service === service && i.readonly)" :key="item.name">{{ item.name }}</option>
          </select>
        </label>
        <label v-if="tool" class="field">
          {{ t("connector.testMcpService") }}
          <select v-model="testService">
            <option value="">{{ t("connector.currentServiceTestCred") }}</option>
            <option
              v-for="item in available.filter((item) => item.name === tool && item.service !== service)"
              :key="item.service"
              :value="item.service"
            >
              {{ item.service }}
            </option>
          </select>
        </label>

        <div v-for="(property, key) in native" :key="key" class="parameter">
          <strong>{{ key }}</strong>
          <small v-if="property.description" class="muted"> · {{ property.description }}</small>
          <div class="pair">
            <label class="field">
              {{ t("connector.argSource") }}
              <select
                :value="mapModes[key] || ''"
                @change="changeMap(String(key), ($event.currentTarget as HTMLSelectElement).value)"
              >
                <option value="">{{ t("connector.omit") }}</option>
                <option value="field">{{ t("connector.businessParams") }}</option>
                <option value="const">{{ t("connector.constValue") }}</option>
              </select>
            </label>
            <label v-if="mapModes[key] === 'field'" class="field">
              {{ t("connector.businessParams") }}
              <select v-model="argMap[key]">
                <option v-for="f in draft.param_schema" :key="f.name" :value="'${' + f.name + '}'">
                  {{ f.label || f.name }}
                </option>
              </select>
            </label>
            <label v-if="mapModes[key] === 'const'" class="field">
              {{ t("connector.constValue") }}
              <input
                :value="typeof argMap[key] === 'string' ? argMap[key] : JSON.stringify(argMap[key])"
                @change="constant(String(key), ($event.currentTarget as HTMLInputElement).value)"
              />
            </label>
          </div>
        </div>
      </template>
    </section>

    <template #footer>
      <p v-if="error" role="alert" class="error">{{ error }}</p>
      <div class="toolbar">
        <button class="btn" type="button" :disabled="busy" @click="save(false)">{{ t("admin.save") }}</button>
        <button class="btn primary" type="button" :disabled="busy" @click="save(true)">{{ t("connector.saveAndTest") }}</button>
      </div>
    </template>
  </DetailDrawer>
  <ConnectorSources v-if="sourcesOpen" :system="system" @close="sourcesOpen = false" @wrap="chooseTool" />
</template>

<style scoped>
.editor-section {
  margin-top: 22px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
}
.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.section-head h3 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 600;
}
.pair {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(210px, 100%), 1fr));
  gap: 0 14px;
}
.parameter {
  margin: 10px 0;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--paper, #faf7f2);
}
.parameter .toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 6px;
}
.chips-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin: 10px 0 12px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--paper, #faf7f2);
  border: 1px solid #ece5d8;
}
.chips-label {
  font-size: 12px;
  color: var(--muted);
  margin-right: 2px;
}
.var-chip {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11.5px;
  padding: 2px 7px;
  border-radius: 4px;
  border: 1px solid #dfcfb8;
  background: #fff;
  color: #6b4118;
  cursor: pointer;
  transition: background 120ms, border-color 120ms;
}
.var-chip.param {
  border-color: #d6ddd5;
  color: #2b5a3d;
}
.var-chip:hover {
  background: #f4e6d3;
  border-color: rgba(138, 75, 18, 0.5);
}
.var-chip.param:hover {
  background: #e9f4ec;
  border-color: rgba(36, 109, 73, 0.45);
}
.ref-card {
  margin: 10px 0 14px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--paper, #faf7f2);
}
.ref-stack {
  display: grid;
  gap: 8px;
}
.ref-card summary {
  cursor: pointer;
  font-size: 13px;
  font-weight: 500;
  color: var(--ink);
}
.ref-body {
  margin-top: 10px;
  display: grid;
  gap: 8px;
}
.ctx-sigs {
  display: grid;
  gap: 5px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid #ece5d8;
  font-size: 12px;
}
.ctx-sigs code {
  color: var(--ink);
  overflow-wrap: anywhere;
}
.ctx-note {
  font-size: 12px;
  margin-bottom: 4px;
}
.ref-note {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
}
.template-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.code-area {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px;
  line-height: 1.5;
}
.mcp-empty-callout {
  margin: 12px 0;
  padding: 14px 16px;
  border-radius: 12px;
  border: 1px dashed #dfcfb8;
  background: #fbf7f0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.mcp-empty-callout p {
  margin: 0;
  font-size: 13px;
}
.mcp-top-action {
  display: flex;
  justify-content: flex-end;
  margin: 8px 0 4px;
}
</style>
