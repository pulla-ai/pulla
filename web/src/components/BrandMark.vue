<script setup lang="ts">
import { computed } from "vue";

const props = withDefaults(
  defineProps<{
    tone?: "dark" | "light";
    size?: number;
  }>(),
  {
    tone: "dark",
    size: 24,
  }
);

const palette = computed(() =>
  props.tone === "dark"
    ? {
        line: "#4a453e",
        done: "#45c47b",
        active: "#e08b3e",
        barDone: "#f6f3ed",
        barActive: "#8b7d6c",
      }
    : {
        line: "#c8c0b2",
        done: "#256c42",
        active: "#8a4b12",
        barDone: "#1e1b18",
        barActive: "#b89878",
      }
);
</script>

<template>
  <svg
    class="pulla-brand-mark"
    :width="size"
    :height="size"
    viewBox="0 0 64 64"
    fill="none"
    aria-hidden="true"
  >
    <line
      x1="18.2"
      y1="13.5"
      x2="18.2"
      y2="50.5"
      :stroke="palette.line"
      stroke-width="2.8"
      stroke-linecap="round"
    />
    <circle cx="18.2" cy="13.5" r="5.8" :fill="palette.done" />
    <rect x="29.4" y="9.9" width="22.2" height="7.2" rx="3.6" :fill="palette.barDone" />
    <circle cx="18.2" cy="32" r="5.8" :fill="palette.done" />
    <rect x="29.4" y="28.4" width="16.4" height="7.2" rx="3.6" :fill="palette.barDone" />
    <circle cx="18.2" cy="50.5" r="5.8" :fill="palette.active" />
    <rect x="29.4" y="46.9" width="10.8" height="7.2" rx="3.6" :fill="palette.barActive" />
  </svg>
</template>
