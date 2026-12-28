<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref } from "vue";
import { t } from "../i18n";

const props = withDefaults(
  defineProps<{
    label?: string;
    message: string;
    confirmText?: string;
    cancelText?: string;
    btnClass?: string;
    danger?: boolean;
    disabled?: boolean;
    title?: string;
  }>(),
  {
    btnClass: "btn ghost danger compact",
    danger: true,
    disabled: false,
    title: "",
  },
);

const emit = defineEmits<{ confirm: [] }>();

const open = ref(false);
const host = ref<HTMLElement | string>("body");
const trigger = ref<HTMLButtonElement | null>(null);
const popover = ref<HTMLElement | null>(null);
const pos = ref<{ top: number; left: number; placement: "top" | "bottom" }>({
  top: 0,
  left: 0,
  placement: "top",
});

function position() {
  const btn = trigger.value;
  if (!btn) return;
  const rect = btn.getBoundingClientRect();
  const popW = popover.value?.offsetWidth || 252;
  const popH = popover.value?.offsetHeight || 96;
  const pad = 12;
  const gap = 8;
  const spaceAbove = rect.top;
  const placement: "top" | "bottom" = spaceAbove > popH + pad + gap ? "top" : "bottom";
  const top = placement === "top" ? rect.top - popH - gap : rect.bottom + gap;
  let left = rect.right - popW;
  if (left < pad) left = pad;
  if (left + popW > window.innerWidth - pad) left = Math.max(pad, window.innerWidth - pad - popW);
  pos.value = { top: Math.max(pad, top), left, placement };
}

function close() {
  if (open.value && popover.value?.contains(document.activeElement)) trigger.value?.focus({ preventScroll: true });
  open.value = false;
  window.removeEventListener("mousedown", onOutside);
  window.removeEventListener("keydown", onKey);
  window.removeEventListener("scroll", close, true);
  window.removeEventListener("resize", close);
}

function onOutside(e: MouseEvent) {
  const target = e.target as Node | null;
  if (trigger.value?.contains(target) || popover.value?.contains(target)) return;
  close();
}

function onKey(e: KeyboardEvent) {
  if (e.key === "Escape") close();
}

async function toggle() {
  if (props.disabled) return;
  if (open.value) {
    close();
    return;
  }
  // Modal dialogs put the rest of the document in the inert layer.
  host.value = trigger.value?.closest("dialog[open]") as HTMLElement || "body";
  open.value = true;
  await nextTick();
  position();
  await nextTick();
  popover.value?.querySelector("button")?.focus({ preventScroll: true });
  window.addEventListener("mousedown", onOutside);
  window.addEventListener("keydown", onKey);
  window.addEventListener("scroll", close, true);
  window.addEventListener("resize", close);
}

function accept() {
  close();
  emit("confirm");
}

onBeforeUnmount(close);
</script>

<template>
  <button
    ref="trigger"
    type="button"
    :class="btnClass"
    :disabled="disabled"
    :title="title || undefined"
    :aria-expanded="open"
    @click.stop="toggle"
  >
    <slot>{{ label || t("confirm.delete") }}</slot>
  </button>
  <Teleport :to="host">
    <div
      v-if="open"
      ref="popover"
      class="confirm-pop"
      role="alertdialog"
      :aria-label="message"
      @keydown.esc.stop.prevent="close"
      aria-modal="false"
      :style="{ top: pos.top + 'px', left: pos.left + 'px' }"
      @click.stop
    >
      <p class="confirm-pop-msg">{{ message }}</p>
      <div class="confirm-pop-actions">
        <button class="btn ghost compact" type="button" @click="close">{{ cancelText || t("confirm.cancel") }}</button>
        <button
          class="btn compact"
          :class="danger ? 'confirm-danger-solid' : 'primary'"
          type="button"
          @click="accept"
        >
          {{ confirmText || t("confirm.confirmDelete") }}
        </button>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.confirm-pop {
  position: fixed;
  z-index: 160;
  width: min(272px, calc(100vw - 24px));
  padding: 12px 14px;
  border-radius: 12px;
  background: #ffffff;
  border: 1px solid #dfd6c7;
  box-shadow: 0 12px 32px -8px rgba(24, 21, 17, 0.24), 0 2px 6px rgba(24, 21, 17, 0.08);
  animation: confirmPopIn 130ms ease-out;
}
@keyframes confirmPopIn {
  from {
    opacity: 0;
    transform: translateY(4px) scale(0.97);
  }
  to {
    opacity: 1;
    transform: none;
  }
}
.confirm-pop-msg {
  margin: 0 0 10px;
  font-size: 13px;
  line-height: 1.5;
  color: var(--ink, #1e1b18);
  word-break: break-word;
}
.confirm-pop-actions {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
}
.confirm-danger-solid {
  background: var(--danger, #b4372f);
  border-color: var(--danger, #b4372f);
  color: #ffffff;
}
.confirm-danger-solid:hover {
  background: #982b24;
  border-color: #982b24;
  color: #ffffff;
}
</style>
