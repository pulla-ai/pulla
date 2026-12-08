<script setup lang="ts">
import { computed, nextTick, onMounted, ref, useId } from "vue";
import { t } from "../i18n";
import type { FullAutoConsent } from "../api";

const props = defineProps<{ saving: boolean; error?: string }>();
const emit = defineEmits<{ cancel: []; accept: [consent: FullAutoConsent] }>();
const id = useId();
const dialog = ref<HTMLDialogElement>();
const heading = ref<HTMLElement>();
const input = ref<HTMLInputElement>();
const step = ref(1);
const checked = ref<number[]>([]);
const phrase = ref("");
const valid = computed(() => ["full auto", "全自动执行"].includes(phrase.value.trim().toLowerCase()));
const terms = ["chat.mode.termScope", "chat.mode.termResponsibility", "chat.mode.termLimits"] as const;
const titles = ["chat.mode.consentTitle", "chat.mode.scopeTitle", "chat.mode.activateTitle"] as const;

async function advance() {
  if (props.saving) return;
  if (step.value === 3) {
    if (checked.value.length === 3 && valid.value) {
      emit("accept", { terms_accepted: true, confirm_steps: 3, ack_phrase: phrase.value.trim() });
    }
    return;
  }
  if (checked.value.length !== 3) return;
  step.value++;
  await nextTick();
  (step.value === 3 ? input.value : heading.value)?.focus();
}

onMounted(() => dialog.value?.showModal());
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="mode-consent" :aria-labelledby="id" @cancel.prevent="!saving && emit('cancel')">
      <form @submit.prevent="advance">
        <header class="consent-head">
          <div class="consent-top">
            <span class="mode-stage">⚡ {{ t("chat.mode.full_auto") }} · {{ step }} / 3</span>
            <div class="step-bars" aria-hidden="true">
              <span v-for="n in 3" :key="n" class="step-bar" :class="{ done: n <= step }" />
            </div>
          </div>
          <h2 :id="id" ref="heading" tabindex="-1">{{ t(titles[step - 1]) }}</h2>
        </header>

        <div class="consent-body">
          <div v-if="step === 1" class="mode-terms">
            <label v-for="(key, i) in terms" :key="key" class="term-card" :class="{ checked: checked.includes(i) }">
              <input v-model="checked" type="checkbox" :value="i" />
              <span>{{ t(key) }}</span>
            </label>
          </div>

          <div v-else-if="step === 2" class="scope-step">
            <p class="mode-warning">{{ t("chat.mode.irreversible") }}</p>
            <div class="mode-scope">
              <section class="scope-card auto-card">
                <h3>{{ t("chat.mode.autoScope") }}</h3>
                <p>{{ t("chat.mode.autoItems") }}</p>
              </section>
              <section class="scope-card guard-card">
                <h3>{{ t("chat.mode.manualScope") }}</h3>
                <p>{{ t("chat.mode.manualItems") }}</p>
              </section>
            </div>
          </div>

          <label v-else class="mode-phrase">
            <span>{{ t("chat.mode.phraseHint") }}</span>
            <input
              ref="input"
              v-model="phrase"
              type="text"
              placeholder="全自动执行 / FULL AUTO"
              autocomplete="off"
              spellcheck="false"
              :disabled="saving"
            />
          </label>

          <p v-if="error" class="error" role="alert">{{ error }}</p>
        </div>

        <footer class="consent-foot">
          <button class="btn ghost" type="button" :disabled="saving" @click="emit('cancel')">{{ t("chat.cancel") }}</button>
          <button
            class="btn"
            :class="step === 3 ? 'activate' : 'primary'"
            type="submit"
            :disabled="saving || (step === 1 && checked.length !== 3) || (step === 3 && !valid)"
          >
            {{ t(step === 1 ? "chat.mode.nextTerms" : step === 2 ? "chat.mode.nextScope" : "chat.mode.activate") }}
          </button>
        </footer>
      </form>
    </dialog>
  </Teleport>
</template>

<style scoped>
.mode-consent {
  box-sizing: border-box;
  position: fixed;
  margin: auto;
  width: min(33rem, calc(100vw - 2rem));
  max-height: 90dvh;
  overflow: auto;
  padding: 0;
  border: 1px solid #e4cfa9;
  border-radius: 16px;
  color: var(--ink);
  background: var(--card, #fffdfa);
  box-shadow: 0 18px 64px rgba(40, 34, 27, 0.24);
}
.mode-consent::backdrop {
  background: rgba(40, 34, 27, 0.42);
}
.mode-consent form {
  display: grid;
}
.consent-head {
  padding: 18px 22px 16px;
  background: #fdf4e4;
  border-bottom: 1px solid #edd7b2;
}
.consent-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.mode-stage {
  color: #8a4b12;
  font-size: 12px;
  font-weight: 650;
}
.step-bars {
  display: flex;
  gap: 5px;
}
.step-bar {
  width: 24px;
  height: 4px;
  border-radius: 999px;
  background: #e7d4b3;
}
.step-bar.done {
  background: #b56516;
}
.consent-head h2 {
  margin: 8px 0 0;
  font-size: 18px;
  line-height: 1.35;
}
.consent-body {
  padding: 18px 22px;
  display: grid;
  gap: 14px;
}
.mode-terms {
  display: grid;
  gap: 10px;
}
.term-card {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  padding: 11px 12px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--paper, #faf7f2);
  font-size: 13.5px;
  line-height: 1.55;
  cursor: pointer;
  transition: border-color 120ms, background 120ms;
}
.term-card.checked {
  border-color: #d6b47e;
  background: #fffcf6;
}
.term-card input {
  flex: none;
  width: 16px;
  height: 16px;
  margin: 3px 0 0;
  accent-color: #925a1a;
}
.scope-step {
  display: grid;
  gap: 12px;
}
.mode-warning {
  margin: 0;
  color: #7c4410;
  background: #fdf4e4;
  border: 1px solid #ecd4a8;
  border-left: 3px solid #c97a16;
  padding: 10px 12px;
  border-radius: 10px;
  font-size: 13px;
  line-height: 1.55;
}
.mode-scope {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 12px;
}
.scope-card {
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--paper, #faf7f2);
}
.scope-card.auto-card {
  border-color: #cde3d3;
  background: #f5fbf7;
}
.scope-card.guard-card {
  border-color: #ead6b3;
  background: #fdf8ee;
}
.scope-card h3 {
  margin: 0 0 6px;
  font-size: 13.5px;
  font-weight: 600;
}
.scope-card p {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--ink-soft, #46413a);
}
.mode-phrase {
  display: grid;
  gap: 8px;
  font-size: 13.5px;
  font-weight: 500;
}
.mode-phrase input {
  width: 100%;
  box-sizing: border-box;
  padding: 9px 12px;
  font-size: 14px;
}
.consent-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
  padding: 14px 22px 18px;
  border-top: 1px solid var(--line);
  background: var(--paper, #faf7f2);
}
.activate {
  background: #8f470c;
  border-color: #8f470c;
  color: #fff;
}
.activate:hover:not(:disabled) {
  background: #773a09;
  border-color: #773a09;
}
</style>
