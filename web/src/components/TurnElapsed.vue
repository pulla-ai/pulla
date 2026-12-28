<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";

const props = defineProps<{
  startedAt?: string | number | null;
}>();

const nowMs = ref(Date.now());
let timer: ReturnType<typeof setInterval> | undefined;

const startMs = computed(() => {
  const raw = props.startedAt;
  if (typeof raw === "number") return Number.isFinite(raw) ? raw : 0;
  if (typeof raw === "string" && raw) {
    const parsed = Date.parse(raw);
    return Number.isFinite(parsed) ? parsed : 0;
  }
  return 0;
});

function stop() {
  if (timer) {
    clearInterval(timer);
    timer = undefined;
  }
}

function start() {
  stop();
  if (!startMs.value) return;
  if (typeof document !== "undefined" && document.hidden) return;
  nowMs.value = Date.now();
  timer = setInterval(() => {
    nowMs.value = Date.now();
  }, 1000);
}

function onVisibilityChange() {
  if (typeof document === "undefined") return;
  if (document.hidden) {
    stop();
  } else {
    nowMs.value = Date.now();
    start();
  }
}

watch(startMs, () => {
  nowMs.value = Date.now();
  start();
});

onMounted(() => {
  start();
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
});

onUnmounted(() => {
  stop();
  if (typeof document !== "undefined") {
    document.removeEventListener("visibilitychange", onVisibilityChange);
  }
});

const label = computed(() => {
  if (!startMs.value) return "00:00";
  const sec = Math.max(0, Math.floor((nowMs.value - startMs.value) / 1000));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const mm = String(m).padStart(2, "0");
  const ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
});
</script>

<template>
  <span class="tp-elapsed">{{ label }}</span>
</template>

<style scoped>
.tp-elapsed {
  font: 11.5px/1 ui-monospace, SFMono-Regular, Menlo, monospace;
  color: #6e685f;
  padding: 2px 6px;
  border-radius: 6px;
  background: #efeae0;
}
</style>
