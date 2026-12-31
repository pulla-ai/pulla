<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { request } from "../../api";
import { t } from "../../i18n";
import { domainText, routeLabel, visibleTemplateTags, type CatalogueItem, type TemplateLampPreview } from "../../workApi";
import { describeFiles } from "../../utils/fileContract";
import DetailDrawer from "../DetailDrawer.vue";

type Preview = {
  version: number | null;
  default_route: string | null;
  descriptions: Record<string, string>;
  routes: { id: string; label: string; steps: TemplateLampPreview[] }[];
};
const props = defineProps<{ item: CatalogueItem; busy: boolean }>();
defineEmits<{ close: []; start: [] }>();
const preview = ref<Preview>();
const routeId = ref("");
const error = ref("");
const route = computed(() => preview.value?.routes.find(r => r.id === routeId.value));
const subtitle = computed(() => {
  const version = props.item.version ? "v" + props.item.version : "";
  const versionKey = version.toLowerCase();
  return [
    domainText(props.item.domain),
    version,
    ...visibleTemplateTags(props.item.domain, props.item.tags).filter((tag) => tag.toLowerCase() !== versionKey),
  ].filter(Boolean).join(" · ");
});
const fields = computed(() => [
  { name: "intent", label: t("work.opening.intentLabel"), required: true },
  ...(props.item.opening_fields || []),
]);

async function load() {
  error.value = "";
  try {
    const data = await request<Preview>(`/api/work/templates/${encodeURIComponent(props.item.kind)}/preview`);
    if (data.version !== props.item.version) throw new Error(t("ledger.previewChanged"));
    preview.value = data;
    routeId.value = data.default_route || data.routes[0]?.id || "";
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  }
}
onMounted(load);
</script>

<template>
  <DetailDrawer :title="item.title" :eyebrow="t('ledger.previewTitle')"
    :subtitle="subtitle"
    @close="$emit('close')">
    <div class="template-preview">
      <p v-if="item.trigger_hint">{{ item.trigger_hint }}</p>
      <p v-if="item.visibility" class="systems">{{ t(item.visibility === 'private' ? 'work.opening.privateDialogue' : 'work.opening.sharedDialogue') }}</p>
      <section>
        <h3>{{ t("ledger.previewInputs") }}</h3>
        <div class="fields">
          <span v-for="f in fields" :key="f.name">{{ f.label || f.name }} <small v-if="f.required">{{ t("work.track.requiredMark") }}</small></span>
        </div>
        <p v-if="item.connector_names?.length" class="systems">
          {{ t("ledger.connectedSystems", { names: item.connector_names.join(t("work.listSep")) }) }}
          <span v-if="item.connector_unverified" class="pill pending">{{ t("ledger.connectorUnverified") }}</span>
        </p>
      </section>
      <p v-if="error" role="alert" class="error">{{ error }}</p>
      <p v-else-if="!preview" role="status">{{ t("ledger.loadingTemplates") }}</p>
      <section v-else-if="route">
        <div class="route-line">
          <h3>{{ t("work.opening.routeLabel") }}</h3>
          <select v-if="preview.routes.length > 1" v-model="routeId" :aria-label="t('work.opening.routeLabel')">
            <option v-for="r in preview.routes" :key="r.id" :value="r.id">{{ routeLabel(r.label || r.id, r.steps.length) }}</option>
          </select>
          <span v-else>{{ routeLabel(route.label || route.id, route.steps.length) }}</span>
        </div>
        <p v-if="preview.routes.length > 1" class="systems">{{ t("ledger.previewRoutesHint") }}</p>
        <ol>
          <li v-for="(step, idx) in route.steps" :key="step.id">
            <span class="number">{{ idx + 1 }}</span>
            <div>
              <div class="step-head">
                <strong>{{ step.label }}</strong>
                <small :class="{ confirm: step.kind === 'action' || step.confirm }">
                  {{ step.kind === 'action' ? t("work.miniStrip.kindAction") : step.kind === 'capture' ? t("work.miniStrip.kindCapture")
                    : step.kind === 'sub_order' ? t("work.sub.kind") : t("work.miniStrip.kindDelivery") }}
                </small>
                <small v-if="step.confirm && step.kind !== 'action'" class="confirm">{{ t("work.track.badgeConfirm") }}</small>
                <small v-if="step.optional">{{ t("work.track.badgeOptional") }}</small>
                <small v-if="step.stoppable">{{ t("work.track.badgeStoppable") }}</small>
              </div>
              <p v-if="step.sub_title">{{ step.sub_title }}</p>
              <p v-if="preview.descriptions[step.id]">{{ preview.descriptions[step.id] }}</p>
              <div v-if="step.expected_files?.length" class="files">
                <span>{{ t("ledger.previewFiles") }}</span>
                <code v-for="file in step.expected_files" :key="file">{{ describeFiles([file], t("work.filesOr"), t("work.listSep"), t("work.anyFileLabel")) }}</code>
              </div>
            </div>
          </li>
        </ol>
      </section>
    </div>
    <template #footer>
      <div class="actions">
        <button type="button" class="btn ghost" @click="$emit('close')">{{ t("work.close") }}</button>
        <button type="button" class="btn primary" :disabled="busy || !route" @click="$emit('start')">
          {{ busy ? t("ledger.preparingSession") : t("ledger.startNow") }}
        </button>
      </div>
    </template>
  </DetailDrawer>
</template>

<style scoped>
.template-preview { display: grid; gap: 22px; grid-template-columns: minmax(0, 1fr); overflow-wrap: anywhere; font-size: 14px; }
h3, p, ol { margin: 0; }
h3 { font-size: 15px; }
p { line-height: 1.65; white-space: pre-line; }
section { border-top: 1px solid var(--line); padding-top: 18px; }
.fields, .step-head, .files, .route-line, .actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.fields, .systems, .files { margin-top: 10px; }
.fields span, code { padding: 4px 8px; border-radius: 6px; background: var(--surface-soft, #f7f4ee); color: var(--ink); }
.fields small, .confirm { color: var(--brand, #8a4b12); }
.route-line { justify-content: space-between; }
.route-line select { width: auto; max-width: 100%; }
.route-line span, .systems, li p, small, .files { color: var(--muted); font-size: 13px; }
ol { list-style: none; padding: 0; }
li { display: grid; grid-template-columns: 26px minmax(0, 1fr); gap: 12px; padding: 18px 0; }
li + li { border-top: 1px solid var(--line); }
.number { border-radius: 50%; background: var(--ink); color: white; line-height: 26px; height: 26px; text-align: center; font-size: 12px; }
.step-head { min-height: 26px; }
.step-head small { font-size: 12px; }
li p { margin-top: 6px; }
.actions { justify-content: flex-end; }
</style>
