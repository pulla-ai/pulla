<script setup lang="ts">
import OutcomeNotes from "./OutcomeNotes.vue";
import { computed, ref, watch } from "vue";
import { RouterLink } from "vue-router";
import { t } from "../../i18n";
import { focusSessionWork, progressText, spawnSubOrder, type Lamp, type Order } from "../../workApi";
import AttachSubOrderModal from "./AttachSubOrderModal.vue";
import NavIcon from "../NavIcon.vue";

const props = defineProps<{ order: Order; step: Lamp; sid?: string; readonly?: boolean; trial?: boolean }>();
const emit = defineEmits<{ changed: [focused?: Order]; redo: [] }>();
const child = computed(() => props.step.sub_order);
const missing = computed(() => child.value?.missing_opening_fields || []);
const scope = ref<Record<string, unknown>>({});
const attachOpen = ref(false), busy = ref(false), error = ref("");
const editable = computed(() => !props.readonly && !props.trial && props.step.state === 'todo' && !props.order.frozen);
const ready = computed(() => missing.value.every(f => scope.value[f.name] !== undefined && scope.value[f.name] !== ""));
const destination = computed(() => ({ path: '/ledger', query: { kind: child.value?.sub_kind, order: child.value?.order_id,
  ...((child.value?.mode === 'attached' || props.order.historical) && child.value?.revision ? { rev: String(child.value.revision) } : {}) } }));
watch(() => props.order.order_id + props.step.id, () => { scope.value = {}; error.value = ""; attachOpen.value = false; });
async function run(action: () => Promise<Order | { child: Order; focus?: Order }>) {
  if (busy.value) return;
  busy.value = true; error.value = "";
  try { const result = await action(); emit('changed', 'focus' in result && result.focus ? result.focus : 'child' in result ? result.child : result); }
  catch (e) { error.value = e instanceof Error ? e.message : String(e); }
  finally { busy.value = false; }
}
function enter() {
  if (props.sid && child.value?.order_id) void run(() => focusSessionWork(props.sid!, child.value!.sub_kind, child.value!.order_id!));
}
</script>

<template>
  <section class="sub-order-card" :class="{ frozen: child?.frozen }">
    <strong class="sub-title"><NavIcon name="layers" :size="13" />{{ child?.subject || child?.sub_title || child?.sub_kind || t('work.sub.kind') }}</strong>
    <div v-if="child?.order_id" class="sub-badges">
      <span class="badge soft">{{ child.mode === 'attached' ? t('work.sub.attached', { revision: child.revision || 1 }) : t('work.sub.derived') }}</span>
      <span v-if="!child.outcome && child.truncated" class="badge soft">{{ t('work.sub.truncated') }}</span>
      <span v-if="!child.outcome && child.has_fallback" class="badge soft">{{ t('work.sub.fallback') }}</span>
    </div>
    <OutcomeNotes :outcome="child?.outcome" />
    <template v-if="child?.order_id">
      <p v-if="child.can_access === false" class="muted">{{ t('work.sub.noAccess') }}</p>
      <template v-else>
        <p v-if="step.state !== 'done' && child.progress" class="muted">
          {{ progressText(child.progress.done, child.progress.skipped || 0, child.progress.total) }}
          <template v-if="child.current_step_label"> · {{ child.current_step_label }}</template>
        </p>
        <p v-if="child.frozen" class="notice-bar" role="status">{{ t('work.sub.frozen') }}</p>
        <button v-if="sid && child.mode === 'derived' && !readonly" class="btn soft compact" :disabled="busy" @click="enter">{{ t(step.state === 'done' ? 'work.sub.view' : 'work.sub.enter') }}</button>
        <RouterLink v-else class="btn soft compact" :to="destination">{{ t('work.sub.view') }}</RouterLink>
      </template>
      <p v-if="child.mode === 'attached' && (child.latest_revision || 0) > (child.revision || 0)" class="sub-update">
        {{ t('work.sub.updated') }} <button v-if="!readonly && !trial" class="link-btn" @click="emit('redo')">{{ t('work.sub.reattach') }}</button>
      </p>
    </template>
    <template v-else-if="editable">
      <form v-if="child?.can_spawn !== false" class="sub-opening" @submit.prevent="run(() => spawnSubOrder(order, step.id, scope, sid))">
        <p v-if="missing.length" class="muted">{{ t('work.sub.missing') }}</p>
        <label v-for="f in missing" :key="f.name" class="field">{{ f.label || f.name }}
          <select v-if="f.type === 'select'" v-model="scope[f.name]" required><option disabled :value="undefined">{{ t('work.opening.select') }}</option><option v-for="v in f.options || []" :key="v" :value="v">{{ v }}</option></select>
          <input v-else-if="f.type === 'number'" v-model.number="scope[f.name]" type="number" required />
          <input v-else v-model="scope[f.name]" :type="f.type === 'date' ? 'date' : 'text'" required />
        </label>
        <button class="btn primary sm" :disabled="busy || !ready">{{ t('work.sub.spawn') }}</button>
      </form>
      <p v-else class="muted">{{ t('work.sub.disabled') }}</p>
      <button class="btn ghost compact" :disabled="busy" @click="attachOpen = true">{{ t('work.sub.attach') }}</button>
    </template>
    <p v-else-if="!child?.order_id" class="muted">{{ t('work.sub.grey') }}</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <AttachSubOrderModal v-if="attachOpen" :order="order" :step="step.id" :sid="sid" @close="attachOpen = false" @attached="attachOpen = false; emit('changed', $event)" />
  </section>
</template>

<style scoped>
.sub-order-card { border: 1px solid var(--line); border-radius: 12px; padding: 14px; margin-bottom: 12px; background: var(--surface-soft); min-width: 0; overflow-wrap: anywhere; }
.sub-order-card.frozen { border-color: #c69238; } .sub-title { display: inline-flex; align-items: center; gap: 6px; line-height: 1.5; }
.sub-badges { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }
.sub-opening { display: grid; gap: 10px; margin: 12px 0; } .sub-opening button { justify-self: start; }
.sub-update { font-size: 12px; line-height: 1.6; margin-bottom: 0; } p { line-height: 1.6; }
</style>
