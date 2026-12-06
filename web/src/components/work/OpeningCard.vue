<script setup lang="ts">
import { domainText } from "../../workApi";
import { computed, onMounted, onBeforeUnmount, ref, watch } from "vue";
import { request } from "../../api";
import { t } from "../../i18n";
import { post, routeLabel, type CatalogueItem, type WorkCard } from "../../workApi";

const props = defineProps<{ sid: string; card?: WorkCard | null; initialKind?: string }>();
const emit = defineEmits<{ changed: [relay?: string]; cancel: [relay?: string] }>();

const items = ref<CatalogueItem[]>([]);
const kind = ref(props.initialKind || "");
const intent = ref("");
const scope = ref<Record<string, any>>({});
const preview = ref<WorkCard | null>(null);
const error = ref("");
const optionsLoading = ref(false);
let optionRequest = 0;
let optionTimer: ReturnType<typeof setTimeout> | undefined;
const busy = ref(false);


const isEphemeralLaunch = computed(() => {
  if (!props.sid) return false;
  try {
    return sessionStorage.getItem("pulla.ephemeral_open." + props.sid) === "1";
  } catch {
    return false;
  }
});

const domains = computed(() => [...new Set(items.value.map((item) => item.domain))]);
const chosen = computed(() => items.value.find((x) => x.kind === kind.value));
watch(chosen, (item) => {
  for (const field of item?.opening_fields || []) {
    if (!(field.name in scope.value) && field.default !== undefined) scope.value[field.name] = field.default;
  }
});


function restore(card?: WorkCard | null) {
  if (!card || card.type !== "opening") return;
  kind.value = card.kind || "";
  intent.value = card.intent || "";
  scope.value = { ...card.scope };
  preview.value = card.id ? card : null;
}
watch(() => props.card, restore, { immediate: true });
watch(
  () => props.initialKind,
  (val) => {
    if (val && !preview.value) {
      kind.value = val;
      scope.value = {};
    }
  },
);

onMounted(async () => {
  try {
    items.value = (await request<{ templates: CatalogueItem[] }>("/api/work/templates")).templates;
    if (props.initialKind && items.value.some((tpl) => tpl.kind === props.initialKind)) {
      kind.value = props.initialKind;
    } else {
      kind.value ||= items.value[0]?.kind || "";
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  }
});

function invalidate() {
  delete scope.value.goal;
  delete scope.value.route;
}

async function refreshOptions() {
  const requestId = ++optionRequest;
  if (!kind.value || !props.sid) return;
  optionsLoading.value = true;
  error.value = "";
  try {
    const info = await post<WorkCard>("/api/work/open/options", {
      session_id: props.sid, kind: kind.value, scope: scope.value,
    });
    if (requestId === optionRequest) preview.value = info;
  } catch (e) {
    if (requestId === optionRequest) {
      preview.value = null;
      error.value = e instanceof Error ? e.message : t("work.operationFailed");
    }
  } finally {
    if (requestId === optionRequest) optionsLoading.value = false;
  }
}
watch([kind, scope], () => {
  ++optionRequest;
  optionsLoading.value = true;
  clearTimeout(optionTimer);
  optionTimer = setTimeout(refreshOptions, 150);
}, { deep: true, immediate: true });
onBeforeUnmount(() => { ++optionRequest; clearTimeout(optionTimer); });

function selectRoute(e: Event) {
  scope.value.route = (e.target as HTMLSelectElement).value;
  delete scope.value.goal;
}

function endpoint(e: Event) {
  scope.value.goal = (e.target as HTMLSelectElement).value;
}

async function act(action: string) {
  if (busy.value || (action === "open" && (optionsLoading.value || !preview.value))) return;
  busy.value = true;
  error.value = "";
  try {
    if (action === "cancel") {
      await post("/api/work/open/cancel", { session_id: props.sid });
      emit("cancel");
      return;
    }
    const card = await post<WorkCard>("/api/work/open/preview", {
        session_id: props.sid,
        kind: kind.value,
        intent: intent.value,
        scope: { ...scope.value, route: preview.value?.route_type, goal: scope.value.goal || preview.value?.goal || preview.value?.route_type },
        ...(props.card?.continues
          ? { continues: props.card.continues.order_id, continues_kind: props.card.continues.kind }
          : {}),
      });
    await post("/api/work/open", { session_id: props.sid, card_id: card.id });
    emit("changed", t("work.opening.relayOpened"));
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <form class="opening-panel" @submit.prevent="act('open')">
    <header class="opening-head">
      <div>
        <h3>{{ t("work.opening.title") }}</h3>
        <p class="muted">{{ t("work.opening.subtitle") }}</p>
        <p v-if="preview?.continues || card?.continues" class="continues-pill">
          {{ t("work.opening.continuesFrom", { target: (preview?.continues || card?.continues)?.intent || (preview?.continues || card?.continues)?.order_id?.slice(0, 8) || "" }) }}
        </p>
      </div>
    </header>

    <div class="opening-fields">
      <label class="field">
        {{ t("work.opening.templateLabel") }}
        <select
          v-model="kind"
          @change="
            scope = {};
            invalidate();
          "
        >
          <optgroup v-for="domain in domains" :key="domain" :label="domainText(domain)">
            <option v-for="tpl in items.filter((item) => item.domain === domain)" :key="tpl.kind" :value="tpl.kind">
              {{ tpl.title }}
            </option>
          </optgroup>
        </select>
      </label>

      <label class="field">
        {{ t("work.opening.intentLabel") }}
        <input v-model="intent" required :placeholder="t('work.opening.intentPlaceholder')" />
      </label>

      <div v-if="chosen?.opening_fields?.length" class="opening-fields-grid"><template v-for="f in chosen.opening_fields" :key="f.name">
        <label v-if="['boolean', 'switch', 'bool'].includes(f.type)" class="check-row">
          <input v-model="scope[f.name]" type="checkbox" @change="invalidate" />
          <span>{{ f.label }}<em v-if="f.required" class="required-mark"> *</em></span>
        </label>
        <label v-else class="field">
          <span>{{ f.label }}<em v-if="f.required" class="required-mark"> *</em></span>
          <select v-if="f.options?.length" v-model="scope[f.name]" @change="invalidate">
            <option v-for="o in f.options" :key="o" :value="o">{{ o }}</option>
          </select>
          <input v-else v-model="scope[f.name]" :required="f.required" @input="invalidate" />
        </label>
      </template></div>
    </div>

    <p v-if="optionsLoading" class="muted" role="status">{{ t("work.opening.updatingSteps") }}</p>
    <section v-if="preview" class="opening-preview" :aria-busy="optionsLoading">
      <div class="form-grid-2">
        <label class="field">
          {{ t("work.opening.routeLabel") }}
          <select :value="preview.route_type" @change="selectRoute">
            <option v-for="(label, id) in preview.route_labels" :key="id" :value="id">{{ routeLabel(String(label), preview.routes?.[id]?.length) }}</option>
          </select>
        </label>
        <label class="field">
          {{ t("work.opening.goalLabel") }}
          <select :value="preview.goal" @change="endpoint">
            <option :value="preview.route_type">{{ t("work.opening.fullRoute") }}</option>
            <option
              v-for="o in (preview.choices || []).filter((x) => preview?.routes?.[preview.route_type || '']?.includes(x.value))"
              :key="o.value"
              :value="o.value"
            >
              {{ o.label }}
            </option>
          </select>
        </label>
      </div>

      <div class="mini-rail-box design-rail-box" style="margin-top: 10px">
        <div class="mini-rail">
          <template v-for="(stepId, idx) in preview.steps" :key="stepId">
            <span v-if="idx > 0" class="mini-wire" />
            <div class="mini-node design-node kind-delivery" :title="preview.labels?.[stepId] || stepId">
              <span class="mini-bead">{{ idx + 1 }}</span>
              <span class="mini-label">{{ preview.labels?.[stepId] || stepId }}</span>
            </div>
          </template>
        </div>
      </div>
      <ul class="opening-deliverables">
        <li v-for="stepId in preview.steps" :key="stepId">
          <strong>{{ preview.labels?.[stepId] || stepId }}</strong>
          <span>{{ preview.expected_files?.[stepId]?.join(t("work.listSep")) }}</span>
        </li>
      </ul>
    </section>

    <p v-if="error" class="error" role="alert">{{ error }}</p>

    <div class="opening-foot">
      <button class="btn ghost" type="button" @click="act('cancel')">
        {{ isEphemeralLaunch ? t("work.opening.cancelEphemeral") : card?.type === "opening" ? t("work.opening.cancelInChat") : t("work.cancel") }}
      </button>
      <button class="btn primary" type="submit" :disabled="busy || optionsLoading || !kind || !preview">
        {{ busy ? t("work.opening.opening") : t("work.opening.confirmOpen") }}
      </button>
    </div>
  </form>
</template>

<style scoped>
.opening-deliverables { list-style: none; padding: 0; margin: 12px 0 0; }
.opening-deliverables li { display: flex; flex-wrap: wrap; gap: 8px 16px; padding: 6px 0; font-size: 13px; }
.opening-deliverables span { color: var(--muted); }
.opening-panel {
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 16px;
  padding: 18px;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  gap: 14px;
}
.opening-panel > *, .opening-fields, .opening-panel .field { min-width: 0; }
.opening-panel input, .opening-panel select { width: 100%; min-width: 0; box-sizing: border-box; }
.opening-panel input[type="checkbox"] { width: auto; }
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
  padding: 2px 9px;
  border-radius: 999px;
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
.opening-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid #f0ebe2;
}
.opening-foot { position: sticky; bottom: 0; background: var(--card); padding: 12px 10px max(12px,env(safe-area-inset-bottom)); border-top: 1px solid var(--line); }
</style>
