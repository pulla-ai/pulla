<script setup lang="ts">
import { computed } from "vue";
import type { RouteDraft, SlotDraft, TemplateDraft } from "../../api";
import { t } from "../../i18n";

const props = defineProps<{ draft: TemplateDraft }>();
const emit = defineEmits<{ change: [draft: TemplateDraft] }>();

function update<K extends keyof TemplateDraft>(key: K, value: TemplateDraft[K]) {
  emit("change", { ...props.draft, [key]: value });
}

function updateSlot(index: number, patch: Partial<SlotDraft>) {
  const slots = [...(props.draft.slots || [])];
  slots[index] = { ...slots[index], ...patch };
  update("slots", slots);
}

function addSlot(kind: SlotDraft["kind"]) {
  const slots = [...(props.draft.slots || [])];
  const id = kind === "delivery" ? `fact_${slots.length + 1}` : `cap_${slots.length + 1}`;
  slots.push({
    id,
    label: "",
    description: "",
    kind,
    handler: kind === "delivery" ? "" : "",
  });
  update("slots", slots);
}

function removeSlot(index: number) {
  const slots = [...(props.draft.slots || [])];
  slots.splice(index, 1);
  update("slots", slots);
}

function updateRoute(index: number, patch: Partial<RouteDraft>) {
  const routes = [...(props.draft.routes || [])];
  routes[index] = { ...routes[index], ...patch };
  update("routes", routes);
}

function addRoute() {
  const routes = [...(props.draft.routes || [])];
  routes.push({ id: `route_${routes.length + 1}`, label: "", steps: [], confirm: [] });
  update("routes", routes);
}

function stepsText(route: RouteDraft) {
  return (route.steps || []).join(", ");
}

function confirmText(route: RouteDraft) {
  return (route.confirm || []).join(", ");
}

const goalsText = computed(() =>
  Object.entries(props.draft.goals || {})
    .map(([key, value]) => `${key}: ${value}`)
    .join("\n")
);

function setGoals(text: string) {
  const goals: Record<string, string> = {};
  for (const line of text.split("\n")) {
    const idx = line.indexOf(":");
    if (idx > 0) goals[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
  }
  update("goals", goals);
}

const facts = computed(() => (props.draft.slots || []).map((slot, index) => ({ slot, index })).filter((item) => item.slot.kind === "delivery"));
const caps = computed(() => (props.draft.slots || []).map((slot, index) => ({ slot, index })).filter((item) => item.slot.kind !== "delivery"));
</script>

<template>
  <div class="preview-scroll">
    <div class="draft-grid">
      <label class="field">
        {{ t("studio.draft.businessName") }}
        <input :value="draft.title || ''" @change="update('title', ($event.target as HTMLInputElement).value)" />
      </label>
      <label class="field">
        {{ t("studio.draft.templateKind") }}
        <input :value="draft.kind || ''" @change="update('kind', ($event.target as HTMLInputElement).value)" />
      </label>
    </div>

    <header style="padding: 8px 16px 0">
      <strong>{{ t("studio.draft.humanDeliverablesTitle") }}</strong>
      <p class="hint">{{ t("studio.draft.humanDeliverablesHint") }}</p>
    </header>
    <article v-for="item in facts" :key="item.index" class="slot-card">
      <div class="meta">
        <span class="tag">{{ t("studio.draft.humanTag") }}</span>
        <button class="btn ghost" type="button" @click="removeSlot(item.index)">{{ t("studio.common.remove") }}</button>
      </div>
      <label class="field">{{ t("studio.draft.label") }}<input :value="item.slot.label" @change="updateSlot(item.index, { label: ($event.target as HTMLInputElement).value })" /></label>
      <label class="field">{{ t("studio.draft.id") }}<input :value="item.slot.id" @change="updateSlot(item.index, { id: ($event.target as HTMLInputElement).value })" /></label>
      <label class="field">{{ t("studio.draft.deliveryCriteria") }}<textarea :value="item.slot.description" @change="updateSlot(item.index, { description: ($event.target as HTMLTextAreaElement).value })" /></label>
    </article>
    <div style="padding: 0 16px 12px">
      <button class="btn" type="button" @click="addSlot('delivery')">{{ t("studio.draft.addItem") }}</button>
    </div>

    <header style="padding: 8px 16px 0">
      <strong>{{ t("studio.draft.systemOpsTitle") }}</strong>
      <p class="hint">{{ t("studio.draft.systemOpsHint") }}</p>
    </header>
    <article v-for="item in caps" :key="item.index" class="slot-card capability">
      <div class="meta">
        <span class="tag seal">{{ item.slot.kind === 'action' ? t("studio.draft.actionTag") : t("studio.draft.captureTag") }}</span>
        <button class="btn ghost" type="button" @click="removeSlot(item.index)">{{ t("studio.common.remove") }}</button>
      </div>
      <label class="field">{{ t("studio.draft.id") }}<input :value="item.slot.id" @change="updateSlot(item.index, { id: ($event.target as HTMLInputElement).value })" /></label>
      <label class="field">{{ t("studio.draft.label") }}<input :value="item.slot.label" @change="updateSlot(item.index, { label: ($event.target as HTMLInputElement).value })" /></label>
      <label class="field">{{ t("studio.draft.kind") }}
        <select :value="item.slot.kind" @change="updateSlot(item.index, { kind: ($event.target as HTMLSelectElement).value })">
          <option value="capture">{{ t("studio.draft.captureTag") }}</option>
          <option value="action">{{ t("studio.draft.actionTag") }}</option>
        </select>
      </label>
      <label class="field">{{ t("studio.draft.handler") }}<input :value="item.slot.handler || ''" @change="updateSlot(item.index, { handler: ($event.target as HTMLInputElement).value })" /></label>
      <label class="field">{{ t("studio.draft.actionCriteria") }}<textarea :value="item.slot.description" @change="updateSlot(item.index, { description: ($event.target as HTMLTextAreaElement).value })" /></label>
    </article>
    <div style="padding: 0 16px 12px; display: flex; gap: 8px; flex-wrap: wrap">
      <button class="btn" type="button" @click="addSlot('capture')">{{ t("studio.draft.addCapture") }}</button>
      <button class="btn" type="button" @click="addSlot('action')">{{ t("studio.draft.addAction") }}</button>
    </div>

    <header style="padding: 8px 16px 0">
      <strong>{{ t("studio.draft.routesTitle") }}</strong>
    </header>
    <article v-for="(route, index) in draft.routes || []" :key="index" class="route">
      <label class="field">{{ t("studio.draft.routeIdLabel") }}
        <input :value="route.id" @change="updateRoute(index, { id: ($event.target as HTMLInputElement).value })" />
        <input :value="route.label" @change="updateRoute(index, { label: ($event.target as HTMLInputElement).value })" />
      </label>
      <label class="field">{{ t("studio.draft.routeSteps") }}
        <input :value="stepsText(route)" @change="updateRoute(index, { steps: ($event.target as HTMLInputElement).value.split(/[,，\s]+/).filter(Boolean) })" />
      </label>
      <label class="field">{{ t("studio.draft.routeConfirm") }}
        <input :value="confirmText(route)" @change="updateRoute(index, { confirm: ($event.target as HTMLInputElement).value.split(/[,，\s]+/).filter(Boolean) })" />
      </label>
    </article>
    <div style="padding: 0 16px 12px">
      <button class="btn" type="button" @click="addRoute">{{ t("studio.draft.addRoute") }}</button>
    </div>

    <header style="padding: 8px 16px 0">
      <strong>{{ t("studio.draft.goalsTitle") }}</strong>
      <p class="hint">{{ t("studio.draft.goalsHint") }}</p>
    </header>
    <div style="padding: 0 16px 16px">
      <textarea :value="goalsText" rows="3" @change="setGoals(($event.target as HTMLTextAreaElement).value)" />
    </div>
  </div>
</template>
