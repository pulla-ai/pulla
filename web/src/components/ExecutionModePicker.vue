<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, useId } from "vue";
import { t } from "../i18n";
import type { ExecutionMode, FullAutoConsent, SessionPermission } from "../api";
import FullAutoConsentModal from "./FullAutoConsentModal.vue";
import NavIcon from "./NavIcon.vue";

const props = defineProps<{
  state: SessionPermission | null;
  saving: boolean;
  error: string;
  save: (mode: ExecutionMode | "", makeDefault: boolean, consent?: FullAutoConsent) => Promise<boolean>;
}>();
const emit = defineEmits<{ refresh: [] }>();
const choices = ["strict", "default", "permissive", "full_auto"] as const;
const id = useId();
const trigger = ref<HTMLButtonElement>();
const panel = ref<HTMLDivElement>();
const open = ref(false);
const consent = ref(false);
const current = computed(() => props.state?.effective_permission_level || "default");
const position = ref({ left: "0px", top: "0px", bottom: "auto" });

function place() {
  if (!open.value || !trigger.value || !panel.value) return;
  const rect = trigger.value.getBoundingClientRect();
  const pw = panel.value.offsetWidth;
  const ph = panel.value.offsetHeight;
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - pw - 8));
  const above = rect.top - ph - 6;
  const below = rect.bottom + 6;
  let top: number;
  if (above >= 8) top = above;
  else if (below + ph <= window.innerHeight - 8) top = below;
  else top = Math.max(8, Math.min(above, window.innerHeight - ph - 8));
  position.value = { left: left + "px", top: Math.max(8, top) + "px", bottom: "auto" };
}
function close(focus = true) {
  open.value = false;
  consent.value = false;
  if (focus) nextTick(() => trigger.value?.focus());
}
async function toggle() {
  if (open.value) return close();
  emit("refresh");
  open.value = true;
  await nextTick();
  place();
  panel.value?.querySelector<HTMLElement>('[aria-pressed="true"]')?.focus();
}
function select(mode: ExecutionMode) {
  if (props.saving || !props.state) return;
  if (mode !== "full_auto") {
    return apply(mode);
  }
  if (current.value === mode) close();
  else if (props.state.allow_full_auto) consent.value = true;
}
async function apply(mode: ExecutionMode | "", ack?: FullAutoConsent, makeDefault = false) {
  if (await props.save(mode, mode !== "" && mode !== "full_auto" && makeDefault, ack)) close();
}
function outside(e: PointerEvent) {
  if (open.value && !consent.value && !panel.value?.contains(e.target as Node) && !trigger.value?.contains(e.target as Node)) close(false);
}
onMounted(() => {
  document.addEventListener("pointerdown", outside);
  window.addEventListener("resize", place);
});
onUnmounted(() => {
  document.removeEventListener("pointerdown", outside);
  window.removeEventListener("resize", place);
});
</script>

<template>
  <button
    ref="trigger"
    class="meta-chip meta-chip-btn mode-trigger"
    :class="[`mode-${current}`, { on: open, automatic: current === 'full_auto' }]"
    type="button"
    :aria-label="t('chat.mode.picker', { mode: t(`chat.mode.${current}`) })"
    :aria-expanded="open"
    :aria-controls="open ? id : undefined"
    aria-haspopup="dialog"
    @click="toggle"
  >
    <NavIcon v-if="current === 'full_auto'" name="zap" :size="12" class="mode-bolt" />
    <span v-else class="mode-dot" :class="`dot-${current}`" aria-hidden="true" />
    <span class="meta-val">{{ t(`chat.mode.${current}`) }}</span>
    <span class="meta-caret" aria-hidden="true">{{ open ? "▾" : "▴" }}</span>
  </button>

  <Teleport to="body">
    <div
      v-if="open && !consent"
      :id="id"
      ref="panel"
      role="dialog"
      :aria-label="t('chat.mode.title')"
      class="mode-menu"
      :style="position"
      @keydown.esc.stop="close()"
    >
      <div class="mode-menu-head">
        <strong>{{ t("chat.mode.title") }}</strong>
      </div>
      <div class="mode-list">
        <button
          v-for="mode in choices"
          :key="mode"
          type="button"
          class="mode-choice"
          :class="{ 'is-auto': mode === 'full_auto' }"
          :aria-pressed="current === mode"
          :disabled="saving || !state || (mode === 'full_auto' && !state.allow_full_auto)"
          @click="select(mode)"
        >
          <span class="mode-choice-body">
            <span class="mode-choice-title">
              <NavIcon v-if="mode === 'full_auto'" name="zap" :size="12" class="mode-bolt" />
              <span v-else class="mode-dot" :class="`dot-${mode}`" aria-hidden="true" />
              <b>{{ t(`chat.mode.${mode}`) }}</b>
            </span>
            <small>{{ t(mode === "full_auto" && state && !state.allow_full_auto ? "chat.mode.disabled" : `chat.mode.hint.${mode}`) }}</small>
          </span>
          <span class="mode-check" aria-hidden="true">{{ mode === current ? "✓" : "" }}</span>
        </button>
      </div>

      <p v-if="error" role="alert" class="error mode-err">{{ error }}</p>

      <footer v-if="state">
        <button v-if="current !== 'full_auto' && state.default_permission_level !== current" class="btn ghost compact"
          type="button" :disabled="saving" @click="apply(current, undefined, true)">
          {{ t("chat.mode.makeDefault", { mode: t(`chat.mode.${current}`) }) }}
        </button>
        <button v-if="state.permission_level" class="btn ghost compact" type="button" :disabled="saving" @click="apply('')">
          {{ t("chat.mode.follow") }}
        </button>
      </footer>
    </div>
  </Teleport>

  <FullAutoConsentModal v-if="consent" :saving="saving" :error="error" @cancel="close()" @accept="apply('full_auto', $event)" />
</template>

<style scoped>
.meta-chip.mode-trigger {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  margin: 0;
  padding: 0 8px;
  border-radius: 6px;
  font-size: 12.5px;
  line-height: 1;
  white-space: nowrap;
  flex: 0 0 auto;
  background: transparent;
  border-color: transparent;
  color: var(--muted, #645d53);
}
.meta-chip.mode-trigger:hover,
.meta-chip.mode-trigger.on {
  background: #f3eee5;
  border-color: transparent;
  color: var(--ink);
}
.meta-chip.mode-trigger.automatic {
  color: #7c440c;
  background: #fbf0da;
  border-color: #e4c690;
  font-weight: 550;
}
.meta-chip.mode-trigger.automatic:hover {
  background: #f6e3be;
  border-color: #cfa055;
}
.mode-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: 0 0 auto;
  background: #9a8d7a;
}
.mode-dot.dot-strict { background: #6b7280; }
.mode-dot.dot-default { background: #9b6b37; }
.mode-dot.dot-permissive { background: #2c7a4b; }
.mode-bolt {
  color: var(--brand, #8a4b12);
  flex: 0 0 auto;
}
.mode-menu {
  position: fixed;
  z-index: 90;
  width: min(320px, calc(100vw - 16px));
  max-height: min(76dvh, 480px);
  overflow: auto;
  box-sizing: border-box;
  padding: 10px;
  border: 1px solid var(--line);
  background: var(--card, #fff);
  color: var(--ink);
  border-radius: var(--r-lg, 12px);
  box-shadow: var(--shadow-md, 0 8px 24px -6px rgba(28, 25, 20, 0.1));
}
.mode-menu-head {
  padding: 2px 6px 8px;
  font-size: 12.5px;
  color: var(--ink);
}
.mode-list {
  display: grid;
  gap: 4px;
}
.mode-choice {
  border: 1px solid transparent;
  background: transparent;
  color: inherit;
  border-radius: 10px;
  padding: 8px 10px;
  width: 100%;
  display: flex;
  justify-content: space-between;
  gap: 8px;
  align-items: flex-start;
  text-align: start;
  cursor: pointer;
  font: inherit;
  transition: background 120ms, border-color 120ms;
}
.mode-choice:not(:disabled):hover {
  background: var(--paper, #f6f3ed);
}
.mode-choice[aria-pressed="true"] {
  background: var(--paper, #f6f3ed);
  border-color: #ded2be;
}
.mode-choice.is-auto[aria-pressed="true"],
.mode-choice.is-auto:not(:disabled):hover {
  background: #fdf4e4;
  border-color: #e6c68f;
}
.mode-choice:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.mode-choice-body {
  display: grid;
  gap: 2px;
  min-width: 0;
}
.mode-choice-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.mode-choice b {
  font-size: 13px;
  font-weight: 600;
}
.mode-choice small {
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.45;
}
.mode-check {
  color: var(--brand, #8a4b12);
  font-weight: 700;
  font-size: 13px;
  flex: 0 0 auto;
}
.mode-err {
  margin: 4px 0 8px;
  font-size: 12px;
}
.mode-menu footer {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 6px;
  padding-top: 2px;
}
</style>
