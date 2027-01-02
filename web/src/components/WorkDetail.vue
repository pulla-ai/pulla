<script setup lang="ts">
import type { WorkSummary } from "../api";
import { t, type MessageKey } from "../i18n";
import { localizeStepMissing, localizeOrderNext } from "../utils/workStepDisplay";
const props = defineProps<{ work: WorkSummary }>();
const emit = defineEmits<{ close: [] }>();

function statusText(status?: string) {
  const keys: Record<string, MessageKey> = {
    open: "work.detail.status.open",
    done: "work.detail.status.done",
    closed: "work.detail.status.closed",
    frozen: "work.detail.status.frozen",
  };
  const key = keys[status || ""];
  return key ? t(key) : status || "";
}

function stateText(state?: string) {
  const keys: Record<string, MessageKey> = {
    done: "work.detail.state.done",
    todo: "work.detail.state.todo",
    grey: "work.detail.state.grey",
    closed: "work.detail.state.closed",
  };
  const key = keys[state || ""];
  return key ? t(key) : state || "";
}
</script>

<template>
  <section class="pane">
    <header>
      <div class="brand">{{ t("work.detail.brand") }}</div>
      <h2 class="title">{{ work.subject || work.intent || work.order_id || work.id }}</h2>
      <p class="hint">{{ statusText(work.status) }}</p>
      <button class="btn ghost" type="button" @click="emit('close')">{{ t("work.collapse") }}</button>
    </header>
    <div class="scroll">
      <p v-if="work.error" class="error">{{ work.error }}</p>
      <div class="next">{{ work.frozen?.message || localizeOrderNext(work.next) || t("work.detail.allDelivered") }}</div>
      <div v-for="step in work.steps || []" :key="step.id" class="step">
        <div>
          <span class="state" :class="step.state">{{ stateText(step.state) }}</span>
          <strong>{{ step.label }}</strong>
        </div>
        <p class="hint">{{ localizeStepMissing(step.missing) || step.description }}</p>
      </div>
    </div>
  </section>
</template>
