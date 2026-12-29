<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { t } from "../i18n";
import NavIcon from "./NavIcon.vue";
defineProps<{ title: string; subtitle?: string; eyebrow?: string; wide?: boolean }>();
const emit = defineEmits<{ close: [] }>();
const dialog = ref<HTMLDialogElement>();
let returnFocus: HTMLElement | null = null;
onMounted(() => {
  returnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  dialog.value?.showModal();
});
onBeforeUnmount(() => {
  dialog.value?.close();
  if (returnFocus?.isConnected) returnFocus.focus({ preventScroll: true });
});
function onBackdrop(event: MouseEvent) {
  if (event.target !== dialog.value) return;
  const rect = dialog.value.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) emit("close");
}
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="detail-drawer" :class="{ 'detail-wide': wide }" :aria-label="title" @keydown.esc.stop.prevent="emit('close')" @cancel.prevent="emit('close')" @click="onBackdrop">
      <header class="detail-heading">
        <div class="detail-heading-text"><p v-if="eyebrow" class="detail-eyebrow">{{ eyebrow }}</p><h2>{{ title }}</h2><p v-if="subtitle" class="detail-subtitle">{{ subtitle }}</p></div>
        <button class="btn ghost icon-btn" type="button" :aria-label="t('drawer.close')" autofocus @click="emit('close')"><NavIcon name="close" :size="15" /></button>
      </header>
      <div class="detail-body"><slot /></div>
      <footer v-if="$slots.footer" class="detail-footer"><slot name="footer" /></footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
.detail-drawer { position: fixed; inset: 0 0 0 auto; margin: 0 0 0 auto; width: min(680px, 100vw); max-width: 100vw; height: 100dvh; max-height: 100dvh; padding: 0; overflow: hidden; border: 0; border-left: 1px solid var(--line); background: var(--card, #fff); color: var(--ink); box-shadow: -18px 0 60px #201b1820; }
.detail-drawer[open] { display: flex; flex-direction: column; }
.detail-wide { width: min(1000px, 100vw); }
.detail-drawer::backdrop { background: #211d1845; }
.detail-heading { flex: 0 0 auto; display: flex; align-items: flex-start; gap: 18px; padding: 24px 26px; border-bottom: 1px solid var(--line); }
.detail-heading-text { flex: 1; min-width: 0; }
.detail-heading h2 { margin: 0; font-size: 21px; line-height: 1.45; overflow-wrap: anywhere; }
.detail-eyebrow { margin: 0 0 7px; color: var(--seal); font-size: 12px; }
.detail-subtitle { margin: 7px 0 0; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.detail-body { min-height: 0; overflow-y: auto; overscroll-behavior: contain; padding: 24px 26px; flex: 1; }
.detail-footer { flex: 0 0 auto; padding: 14px 26px; border-top: 1px solid var(--line); }
@media (min-width: 901px) {
  .detail-drawer {
    inset: 10px 10px 10px auto;
    height: calc(100dvh - 20px);
    max-height: calc(100dvh - 20px);
    border: 1px solid var(--line);
    border-radius: 13px;
    box-shadow: 0 12px 44px rgba(24, 20, 16, 0.24);
  }
}
@media (max-width: 600px) { .detail-heading, .detail-body, .detail-footer { padding: 16px; } }
</style>
