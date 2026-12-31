<script setup lang="ts">
import { describeFiles } from "../../utils/fileContract";
import {
  buildGoalOptions,
  buildOpeningSnapshot,
  diffOpeningSnapshots,
  type OpeningChangeKey,
  type OpeningSnapshot,
} from "../../utils/openingQueue";
import { domainText } from "../../workApi";
import { computed, onMounted, onBeforeUnmount, ref, watch } from "vue";
import { RouterLink } from "vue-router";
import { api, request } from "../../api";
import { t } from "../../i18n";
import { post, routeLabel, type CatalogueItem, type WorkCard, type OpeningInput } from "../../workApi";

const props = defineProps<{
  draftPreview?: {template: CatalogueItem; url: string; revision: number};
  running?: boolean;
  sid: string; batch?: boolean; card?: WorkCard | null; initialKind?: string; launch?: boolean; parentId?: string;
  parentKind?: string; ensureSession?: () => Promise<string>; modelConfigured?: boolean;
}>();
const emit = defineEmits<{
  changed: [relay?: string, sid?: string]; cancel: [relay?: string]; draft: [value: OpeningInput]; metadata: [value: CatalogueItem];
}>();
const items = ref<CatalogueItem[]>([]);
const kind = ref(props.initialKind || "");
const intent = ref("");
const scope = ref<Record<string, unknown>>({});
const preview = ref<WorkCard | null>(null);
const error = ref("");
const optionsLoading = ref(false);
const busy = ref(false);
// The second card can arrive after the first has mounted during a streamed reply.
const fetchedModelConfigured = ref(false);
const hasModel = computed(() => (props.modelConfigured !== undefined ? props.modelConfigured : fetchedModelConfigured.value));
const chosenMode = ref<boolean>();
const useAssistant = computed({
  get: () => hasModel.value && (chosenMode.value ?? !props.batch),
  set: (value: boolean) => { chosenMode.value = value; },
});
const highlights = ref<string[]>([]);
const edited = new Set<string>();
let optionRequest = 0;
let timer: ReturnType<typeof setTimeout>;
let glowTimer: ReturnType<typeof setTimeout>;
let lastCard = "";
const domains = computed(() => [...new Set(items.value.map(item => item.domain))]);
const chosen = computed(() => items.value.find(item => item.kind === kind.value));
const filled = (value: unknown) => value != null && String(value).trim() !== "";
const missing = computed(() => [
  ...(!intent.value.trim() ? [{ name: "intent", label: t("work.opening.intentLabel") }] : []),
  ...(chosen.value?.opening_fields || []).filter(f => f.required && !filled(scope.value[f.name])),
  ...(preview.value?.missing_fields?.filter(f => f.name === "route") || []),
]);
const ready = computed(() => Boolean(chosen.value && preview.value && !missing.value.length && !optionsLoading.value));
const changes = computed(() => preview.value?.capability_sources?.filter(c =>
  c.kind === "action" && preview.value?.steps?.includes(c.step)) || []);
const goalOptions = computed(() => buildGoalOptions(preview.value));
const hasMultipleRoutes = computed(() => Object.keys(preview.value?.route_labels || {}).length > 1);
const hasGoalChoices = computed(() => goalOptions.value.length > 0);
const scopeDetailOpen = ref(false);
const parent = computed(() => props.card?.continues);
function input(): OpeningInput {
  return {kind: kind.value, intent: intent.value, scope: { ...scope.value },
    continues: parent.value?.order_id || props.parentId, continues_kind: parent.value?.kind || props.parentKind,
    allow_new_from_active: parent.value ? props.card?.allow_new_from_active === true : !!(props.launch && props.parentId) };
}
watch(chosen, item => {
  if (!item) return;
  for (const field of item.opening_fields) {
    if (!(field.name in scope.value) && field.default !== undefined) scope.value[field.name] = field.default;
  }
  emit("metadata", item);
  emit("draft", input());
});

function restore(card?: WorkCard | null) {
  if (!card || card.type !== "opening" || (card.id && card.id === lastCard)) return;
  const changed: string[] = [];
  const incoming: Record<string, unknown> = {};
  for (const field of card.opening_fields || []) {
    if (field.default !== undefined) incoming[field.name] = field.default;
  }
  Object.assign(incoming, card.draft_scope ?? card.scope ?? {});
  if (kind.value !== card.kind) edited.clear();
  kind.value = card.kind || "";
  if (!edited.has("intent") && intent.value !== (card.intent || "")) {
    intent.value = card.intent || "";
    changed.push("intent");
  }
  for (const key of new Set([...Object.keys(scope.value), ...Object.keys(incoming)])) {
    if (edited.has(key)) continue;
    if (scope.value[key] !== incoming[key]) changed.push(key);
    if (key in incoming) scope.value[key] = incoming[key];
    else delete scope.value[key];
  }
  if (card.route_type && preview.value?.route_type !== card.route_type) changed.push("route");
  if (card.goal && preview.value?.goal !== card.goal) changed.push("goal");
  lastCard = card.id || "";
  if (card.steps) preview.value = card;
  highlights.value = changed;
  clearTimeout(glowTimer);
  glowTimer = setTimeout(() => { highlights.value = []; }, 1600);
}
watch(() => props.card, restore, { immediate: true });
onMounted(async () => {
  if (!props.draftPreview && props.modelConfigured === undefined) {
    api.me().then(r => { fetchedModelConfigured.value = r.model_configured !== false; }).catch(() => {});
  }
  try {
    const kindFilter = props.launch && props.initialKind ? `&kind=${encodeURIComponent(props.initialKind)}` : "";
    items.value = props.draftPreview ? [props.draftPreview.template] :
      (await request<{ templates: CatalogueItem[] }>(`/api/work/templates?summary=1${kindFilter}`)).templates;
    kind.value ||= props.initialKind || items.value[0]?.kind || "";
    if (kind.value && !chosen.value) error.value = t("work.opening.unavailable");
  } catch (e) { error.value = e instanceof Error ? e.message : t("work.operationFailed"); }
});
function edit(name: string) {
  edited.add(name);
  if (name !== "intent" && name !== "goal") {
    delete scope.value.goal;
    if (name !== "route") delete scope.value.route;
  }
  emit("draft", input());
}
function changeTemplate() {
  edited.clear(); lastCard = ""; scope.value = {}; preview.value = null;
  emit("draft", input());
}
watch([kind, scope, () => props.card?.allow_new_from_active, () => parent.value?.order_id], () => {
  const generation = ++optionRequest;
  clearTimeout(timer);
  optionsLoading.value = true;
  timer = setTimeout(async () => {
    if (!kind.value) { optionsLoading.value = false; return; }
    try {
      const draft = props.draftPreview;
      const info = await post<WorkCard>(draft?.url || "/api/work/open/options", {
        ...input(), session_id: props.sid || undefined, draft_no: draft?.revision,
      });
      if (generation === optionRequest) { preview.value = info; error.value = ""; }
    } catch (e) {
      if (generation === optionRequest) { preview.value = null; error.value = e instanceof Error ? e.message : t("work.operationFailed"); }
    } finally { if (generation === optionRequest) optionsLoading.value = false; }
  }, 120);
}, { deep: true, immediate: true });
onBeforeUnmount(() => { optionRequest++; clearTimeout(timer); clearTimeout(glowTimer); });

async function saveEdits() {
  if (!props.sid || !edited.size) return;
  const card = await post<WorkCard>("/api/work/open/draft", { ...input(), session_id: props.sid, expected_card_id: lastCard });
  lastCard = card.id; edited.clear();
}
defineExpose({saveEdits});

// A click while the assistant is finishing applies as long as substantive fields stay unchanged.
const queuedSnapshot = ref<OpeningSnapshot | null>(null);
const queued = computed(() => queuedSnapshot.value !== null);
const snapshot = computed(() =>
  buildOpeningSnapshot(props.sid, input(), useAssistant.value, preview.value, props.card),
);
const changeLabelMap = {
  session: "work.opening.changeSession",
  template: "work.opening.templateLabel",
  version: "work.opening.changeVersion",
  visibility: "work.opening.changeVisibility",
  intent: "work.opening.intentLabel",
  scope: "work.opening.changeScope",
  files: "work.opening.changeFiles",
  continues: "work.opening.changeContinues",
  route: "work.opening.routeLabel",
  goal: "work.opening.goalLabel",
  steps: "work.opening.changeSteps",
  checkpoints: "work.opening.changeCheckpoints",
  impact: "work.opening.changeImpact",
  mode: "work.opening.changeMode",
} as const satisfies Record<OpeningChangeKey, Parameters<typeof t>[0]>;
function cancelQueued() {
  queuedSnapshot.value = null;
}
watch([snapshot, () => props.running, ready, optionsLoading], () => {
  if (!queuedSnapshot.value || optionsLoading.value) return;
  const diffs = diffOpeningSnapshots(queuedSnapshot.value, snapshot.value);
  if (diffs.length || !ready.value) {
    queuedSnapshot.value = null;
    if (diffs.length) {
      const fields = diffs.map((k) => t(changeLabelMap[k])).join(t("work.listSep"));
      error.value = t("work.opening.changedFields", { fields });
    } else {
      error.value = t("work.opening.changed");
    }
  } else if (!props.running) {
    queuedSnapshot.value = null;
    void act("open");
  }
}, { flush: "post" });

async function act(action: "open" | "cancel") {
  if (props.draftPreview || busy.value || (action === "open" && !ready.value)) return;
  if (props.running) {
    if (action === "open") {
      error.value = "";
      queuedSnapshot.value = snapshot.value;
    } else {
      queuedSnapshot.value = null;
    }
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    if (action === "cancel") {
      if (props.sid && lastCard) await post("/api/work/open/cancel", { session_id: props.sid, card_id: lastCard });
      emit("cancel"); return;
    }
    const sid = props.sid || await props.ensureSession?.();
    if (!sid) throw new Error(t("chat.createSessionFailed"));
    const existing = props.sid ? lastCard : (await api.getSession(sid)).work_card?.id;
    if (!existing || edited.size || !props.sid) {
      const card = await post<WorkCard>("/api/work/open/preview", { ...input(), session_id: sid, expected_card_id: existing || "" });
      lastCard = card.id;
      edited.clear();
    }
    await post("/api/work/open", {
      session_id: sid, card_id: lastCard, relay: useAssistant.value ? t("work.opening.relayOpened") : undefined,
    });
    emit("changed", undefined, sid);
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally { busy.value = false; }
}
</script>

<template>
  <form class="opening-panel" :class="{ simulation: draftPreview }" @submit.prevent="act('open')">
    <div class="opening-scroll">
    <header class="opening-head">
      <div>
        <h3>{{ t("work.opening.title") }}</h3>
        <p v-if="parent || parentId" class="continues-pill">
          {{ t("work.opening.continuesFrom", { target: parent?.intent || (parent?.order_id || parentId)?.slice(0, 8) || "" }) }}
        </p>
      </div>
    </header>

    <p v-if="card?.workspace_files?.length" class="muted" style="overflow-wrap:anywhere">
      {{ t("work.associated", { files: card.workspace_files.join(t("work.listSep")) }) }}
    </p>
    <div class="opening-fields">
      <label class="field">
        {{ t("work.opening.templateLabel") }}
        <select
          v-model="kind"
          :disabled="launch || !!card?.id" @change="changeTemplate"
        >
          <optgroup v-for="domain in domains" :key="domain" :label="domainText(domain)">
            <option v-for="tpl in items.filter((item) => item.domain === domain)" :key="tpl.kind" :value="tpl.kind">
              {{ tpl.title }}
            </option>
          </optgroup>
        </select>
      </label>

      <label class="field" :class="{ 'opening-filled': highlights.includes('intent') }">
        <span>{{ t("work.opening.intentLabel") }} <small v-if="!intent.trim()" class="opening-needed">{{ t("work.opening.required") }}</small></span>
        <input v-model="intent" required @input="edit('intent')" :placeholder="t('work.opening.intentPlaceholder')" />
      </label>

      <div v-if="chosen?.opening_fields?.length" class="opening-fields-grid"><template v-for="f in chosen.opening_fields" :key="f.name">
        <label v-if="['boolean', 'switch', 'bool'].includes(f.type)" class="check-row" :class="{ 'opening-filled': highlights.includes(f.name) }">
          <input v-model="scope[f.name]" type="checkbox" @change="edit(f.name)" />
          <span>{{ f.label }} <small v-if="f.required && !filled(scope[f.name])" class="opening-needed">{{ t("work.opening.required") }}</small></span>
        </label>
        <label v-else class="field" :class="{ 'opening-filled': highlights.includes(f.name) }">
          <span>{{ f.label }} <small v-if="f.required && !filled(scope[f.name])" class="opening-needed">{{ t("work.opening.required") }}</small></span>
          <select v-if="f.options?.length" v-model="scope[f.name]" @change="edit(f.name)">
            <option disabled value="">{{ t("work.opening.select") }}</option>
            <option v-for="o in f.options" :key="o" :value="o">{{ o }}</option>
          </select>
          <input v-else v-model="scope[f.name]" :required="f.required" @input="edit(f.name)" />
        </label>
      </template></div>
    </div>

    <p v-if="optionsLoading" class="muted" role="status">{{ t("work.opening.updatingSteps") }}</p>
    <section v-if="preview" class="opening-preview" :aria-busy="optionsLoading">
      <p v-for="issue in preview.runtime_readiness" :key="issue.code + issue.system" class="notice-bar" role="status">
        {{ t(issue.code === 'prod_address' ? 'studio.board.missingAddress' : 'studio.board.missingCredentials',
          { name: issue.system, count: issue.count }) }}
      </p>
      <div v-if="hasMultipleRoutes || hasGoalChoices" class="form-grid-2">
        <label v-if="hasMultipleRoutes" class="field">
          {{ t("work.opening.routeLabel") }}
          <select :value="preview.route_type" :class="{ 'opening-filled': highlights.includes('route') }" @change="scope.route = ($event.target as HTMLSelectElement).value; edit('route')">
            <option v-for="(label, id) in preview.route_labels" :key="id" :value="id">{{ routeLabel(String(label), preview.routes?.[id]?.length) }}</option>
          </select>
        </label>
        <label v-if="hasGoalChoices" class="field">
          {{ t("work.opening.goalLabel") }}
          <select :value="preview.goal" :class="{ 'opening-filled': highlights.includes('goal') }" @change="scope.goal = ($event.target as HTMLSelectElement).value; edit('goal')">
            <option :value="preview.route_type">{{ t("work.opening.fullRoute") }}</option>
            <option
              v-for="o in goalOptions"
              :key="o.value"
              :value="o.value"
            >
              {{ o.label }}
            </option>
          </select>
        </label>
      </div>

      <p v-if="!preview.steps?.length" class="muted">{{ t("studio.board.openingPreviewNoSteps") }}</p>
      <div v-if="changes.length" class="opening-impact">
        <strong>{{ t("work.stage.impact") }}</strong>
        <div v-for="c in changes" :key="c.step + c.handler">{{ [c.step_label, c.system, c.title].filter(Boolean).join(" · ") }}</div>
      </div>
      <ul class="opening-deliverables">
        <li v-for="(stepId, idx) in preview.steps" :key="stepId">
          <b>{{ idx + 1 }}</b>
          <strong>{{ preview.labels?.[stepId] || stepId }}
            <small v-if="preview.optional_steps?.includes(stepId)" class="tag">{{ t('work.track.badgeOptional') }}</small>
            <small v-if="preview.action_steps?.includes(stepId)" class="tag">{{ t('work.miniStrip.kindAction') }}</small>
            <small v-else-if="preview.confirm_steps?.includes(stepId)" class="tag">{{ t('work.track.badgeConfirm') }}</small>
          </strong>
          <span>{{ describeFiles(preview.expected_files?.[stepId] || [], t("work.filesOr"), t("work.listSep"), t("work.anyFileLabel")) }}</span>
        </li>
      </ul>
    </section>

    <p v-if="error" class="error" role="alert">{{ error }}</p>

    </div>
    <div v-if="!draftPreview" class="opening-foot">
      <div v-if="preview && !optionsLoading" class="opening-scope">
        <div class="opening-scope-row">
          <span>{{ t(preview.visibility === 'private' ? 'work.opening.privateScope' : 'work.opening.sharedScope') }}</span>
          <button
            type="button"
            class="link-btn opening-scope-more"
            :aria-expanded="scopeDetailOpen"
            @click="scopeDetailOpen = !scopeDetailOpen"
          >
            {{ scopeDetailOpen ? t("work.opening.hideArchiveNote") : t("work.opening.viewArchiveNote") }}
          </button>
        </div>
        <p v-if="scopeDetailOpen" class="opening-scope-detail">
          {{ t(preview.visibility === 'private' ? 'work.opening.privateDialogue' : 'work.opening.sharedDialogue') }}
        </p>
      </div>
      <small v-if="!hasModel" class="opening-missing">
        {{ t("work.opening.noModelManualHint") }}
        <RouterLink to="/me/settings?tab=model">{{ t("work.opening.configureModelLink") }}</RouterLink>
      </small>
      <small v-if="missing.length" class="opening-missing">{{ t("work.opening.stillMissing", { labels: missing.map(f => f.label).join(t("work.listSep")) }) }}</small>
      <label v-if="hasModel" class="opening-manual-opt">
        <input type="checkbox" :checked="!useAssistant" @change="useAssistant = !($event.target as HTMLInputElement).checked" />
        <span>{{ t("work.opening.manualAfterOpen") }}</span>
      </label>
      <button v-if="queued" class="btn ghost" type="button" @click="cancelQueued">{{ t("work.opening.cancelQueue") }}</button>
      <button v-else class="btn ghost" type="button" :disabled="busy || running" @click="act('cancel')">
        {{ batch ? t("work.dismissOne") : launch ? t("work.opening.cancelEphemeral") : card?.type === "opening" ? t("work.opening.cancelInChat") : t("work.cancel") }}
      </button>
      <button class="btn primary" type="submit" :disabled="busy || !!queued || !ready" :aria-busy="busy || !!queued">
        {{ queued ? t("work.opening.queued") : running ? t("work.opening.assistantBusy") : busy ? t("work.opening.opening") : t("work.opening.confirmOpen") }}
      </button>
    </div>
  </form>
</template>

<style scoped>
.opening-impact { border-left:3px solid var(--seal); padding:6px 12px; font-size:13px; line-height:1.65; overflow-wrap:anywhere; }
.opening-scope { flex: 1 0 100%; font-size: 12px; line-height: 1.5; color: var(--muted); margin: 0 0 2px; }
.opening-scope-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; }
.opening-scope-more { font-size: 12px; flex-shrink: 0; }
.opening-scope-detail { margin: 6px 0 0; padding: 7px 10px; border-radius: 7px; background: var(--surface-soft, #faf7f2); border: 1px solid var(--line); font-size: 12px; line-height: 1.6; color: var(--muted); }
.opening-manual-opt { display: inline-flex; align-items: center; gap: 5px; margin-right: auto; font-size: 12px; color: var(--muted); cursor: pointer; }
.opening-manual-opt input { margin: 0; accent-color: var(--ink); }
.opening-foot { flex-wrap:wrap; }

.opening-deliverables { list-style: none; padding: 0; margin: 12px 0 0; }
.opening-deliverables li { display: grid; grid-template-columns: 22px minmax(0, 1fr); gap: 3px 9px; padding: 8px 0; font-size: 13px; overflow-wrap: anywhere; }
.opening-deliverables li + li { border-top: 1px solid var(--line); }
.opening-deliverables b { grid-row: span 2; border-radius: 50%; background: var(--card, white); border: 1px solid var(--line); height: 22px; text-align: center; line-height: 20px; font-size: 12px; }
.opening-deliverables span { color: var(--muted); }
.opening-panel.simulation { height: auto; flex: none; }
.simulation .opening-scroll { overflow: visible; }
.opening-fields-grid .check-row { grid-column: 1 / -1; }
.opening-foot .opening-missing { max-height: 3.2em; overflow: auto; }
.opening-disclosure { margin: 10px 0 0; padding-top: 10px; border-top: 1px solid var(--line); font-size: 12.5px; line-height: 1.65; }
.opening-panel {
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 12px;
  display: flex; flex-direction: column; height: 100%; min-height: 0; overflow: hidden; box-sizing: border-box;
  min-width: 0;
}
.opening-scroll { flex: 1 1 auto; min-height: 0; overflow-y: auto; overscroll-behavior: contain; display: flex; flex-direction: column; gap: 14px; padding: 18px; }
.opening-needed {
  display: inline-block;
  margin-left: 4px;
  padding: 0 6px;
  border-radius: 4px;
  background: #fbf1df;
  color: #8a4b12;
  font-size: 11px;
  font-weight: 500;
}
.opening-missing { color: var(--muted); font-weight: normal; font-size: 12px; }
.opening-missing a { color: var(--brand, #8a4b12); text-decoration: underline; text-underline-offset: 2px; font-weight: 500; }
.opening-missing a:hover { color: #5a300a; }
.opening-filled { border-radius: 8px; }
.opening-filled input,
.opening-filled select { animation: opening-field-glow 1.6s ease-out; }
@keyframes opening-field-glow {
  0% { background: #e6f4ea; border-color: #4f9a69; box-shadow: 0 0 0 3px rgba(38, 114, 71, 0.14); }
  100% { background: #fff; border-color: var(--line); box-shadow: none; }
}
@media (prefers-reduced-motion: reduce) { .opening-filled input, .opening-filled select { animation: none; } }
.opening-panel > *, .opening-fields, .opening-panel .field { min-width: 0; }
.opening-panel input, .opening-panel select { width: 100%; min-width: 0; box-sizing: border-box; }
.opening-panel input:is([type="checkbox"], [type="radio"]) { width: auto; }
.opening-panel .form-grid-2 { grid-template-columns: repeat(auto-fit, minmax(min(100%, 220px), 1fr)); }
.opening-deliverables span { overflow-wrap: anywhere; }
.opening-head h3 {
  margin: 0;
  font-size: 16px;
}
.opening-head p {
  margin: 4px 0 0;
  font-size: 12.5px;
}
.continues-pill {
  display: inline-block;
  margin-top: 6px !important;
  padding: 2px 8px;
  border-radius: 5px;
  background: var(--brand-soft, #f4e6d3);
  color: var(--brand, #8a4b12);
  font-size: 12px !important;
}
.opening-fields {
  display: grid;
  gap: 10px;
}
.opening-preview {
  padding: 12px;
  border-radius: 12px;
  background: var(--surface-soft, #faf7f2);
  border: 1px solid var(--line);
}
.opening-foot { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 6px 10px;
  flex: 0 0 auto; position: relative; z-index: 1; background: var(--card, white);
  padding: 12px 16px max(12px, env(safe-area-inset-bottom)); border-top: 1px solid var(--line); }
.opening-missing { flex: 1 0 100%; overflow-wrap: anywhere; }
</style>
