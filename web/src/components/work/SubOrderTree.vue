<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { request } from "../../api";
import { t } from "../../i18n";
import { orderPath, sharePath, type Order, type SubOrderStepState } from "../../workApi";
import OutcomeNotes from "./OutcomeNotes.vue";
import ArtifactPreview from "./ArtifactPreview.vue";
import NavIcon from "../NavIcon.vue";

const props = withDefaults(defineProps<{ child: SubOrderStepState; ancestors?: string[] }>(), { ancestors: () => [] });
const opened = ref(false), loading = ref(false), error = ref("");
const view = ref<Order>();
const key = computed(() => `${props.child.sub_kind}:${props.child.order_id}:${props.child.revision || ''}`);
const path = computed(() => [...props.ancestors, key.value]);
let serial = 0;
watch(key, () => { ++serial; view.value = undefined; opened.value = false; error.value = ""; loading.value = false; });
async function toggle() {
  opened.value = !opened.value;
  if (!opened.value || view.value || loading.value || !props.child.order_id || props.ancestors.includes(key.value)) return;
  const seq = ++serial;
  loading.value = true; error.value = "";
  try {
    const qs = new URLSearchParams({ include_in_progress: "1" });
    if (props.child.revision) qs.set("revision", String(props.child.revision));
    const result = await request<Order>(sharePath(props.child.sub_kind, props.child.order_id) + "?" + qs);
    if (seq === serial) view.value = result;
  } catch (e) { if (seq === serial) error.value = e instanceof Error ? e.message : String(e); }
  finally { if (seq === serial) loading.value = false; }
}
</script>

<template>
  <section class="sub-tree">
    <div class="sub-tree-heading">
      <strong class="sub-tree-title"><NavIcon name="layers" :size="13" />{{ child.subject || child.sub_title || child.sub_kind }}</strong>
      <span v-if="child.order_id" class="tag">
        {{ child.mode === 'attached' ? t('work.sub.attached', { revision: child.revision || 1 }) : t('work.sub.derived') }}
      </span>
      <span v-if="!child.outcome && child.has_fallback" class="tag">{{ t('work.sub.fallback') }}</span>
      <span v-if="!child.outcome && child.truncated" class="tag">{{ t('work.sub.truncated') }}</span>
    </div>
    <OutcomeNotes :outcome="child.outcome" />
    <p v-if="child.can_access === false" class="muted">{{ t('work.sub.noAccess') }}</p>
    <template v-else-if="child.order_id && !ancestors.includes(key)">
      <button class="btn ghost compact" :aria-expanded="opened" @click="toggle">{{ t(opened ? 'work.sub.collapse' : 'work.sub.expand') }}</button>
      <div v-if="opened" class="sub-tree-contents">
        <p v-if="loading" role="status">{{ t('work.sub.loading') }}</p><p v-if="error" class="error" role="alert">{{ error }}</p>
        <article v-for="(step, i) in view?.steps || []" :key="step.id">
          <strong>{{ step.state === 'done' ? '✓' : step.state === 'skipped' ? '↷' : i + 1 }} · {{ step.label }}</strong>
          <span v-if="step.is_fallback" class="tag">{{ t('work.sub.fallback') }}</span>
          <p v-if="step.skip_reason" class="muted">{{ step.skip_reason }}</p>
          <ArtifactPreview v-for="file in step.files" :key="file.sha256 + file.filename" :file="file" :root="orderPath(view!.kind, view!.order_id)" :revision="view!.revision" />
          <SubOrderTree v-if="step.sub_order" :child="step.sub_order" :ancestors="path" />
        </article>
      </div>
    </template>
  </section>
</template>

<style scoped>
.sub-tree { min-width: 0; margin-top: 12px; padding: 12px; border: 1px solid var(--line); border-radius: 12px; overflow-wrap: anywhere; }
.sub-tree-heading { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.sub-tree-title { display: inline-flex; align-items: center; gap: 5px; }
.sub-tree-contents { margin-top: 10px; border-left: 2px solid var(--line); padding-left: 12px; }
article + article { border-top: 1px solid var(--line); margin-top: 12px; padding-top: 12px; }
@media(max-width: 600px) { .sub-tree { padding: 8px; } .sub-tree-contents { padding-left: 6px; } }
</style>
