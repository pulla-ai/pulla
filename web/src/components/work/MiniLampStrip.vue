<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { t } from "../../i18n";
import type { TemplateLampPreview } from "../../workApi";
import NavIcon from "../NavIcon.vue";

const props = withDefaults(
  defineProps<{
    lamps?: TemplateLampPreview[];
  }>(),
  {
    lamps: () => [],
  },
);

const railBox = ref<HTMLElement | null>(null);
const canScrollLeft = ref(false);
const canScrollRight = ref(false);

const count = computed(() => props.lamps.length);

function syncScroll() {
  const el = railBox.value;
  if (!el) {
    canScrollLeft.value = false;
    canScrollRight.value = false;
    return;
  }
  canScrollLeft.value = el.scrollLeft > 4;
  canScrollRight.value = el.scrollLeft + el.clientWidth < el.scrollWidth - 4;
}

function nudge(dir: -1 | 1) {
  const el = railBox.value;
  if (!el) return;
  el.scrollBy({ left: dir * 210, behavior: "smooth" });
}

function lampTitle(lamp: TemplateLampPreview, index: number): string {
  const kindLabel =
    lamp.kind === "sub_order"
      ? t("work.sub.kind")
      : lamp.kind === "action"
      ? t("work.miniStrip.kindAction")
      : lamp.kind === "capture"
        ? t("work.miniStrip.kindCapture")
        : lamp.confirm
          ? t("work.miniStrip.kindDeliveryConfirm")
          : t("work.miniStrip.kindDelivery");
  return t("work.miniStrip.stepTitle", {
    index: index + 1,
    label: lamp.label || t("work.unnamedStep"),
    kind: kindLabel,
  });
}

let ro: ResizeObserver | null = null;
onMounted(async () => {
  await nextTick();
  syncScroll();
  if (railBox.value && typeof ResizeObserver !== "undefined") {
    ro = new ResizeObserver(syncScroll);
    ro.observe(railBox.value);
  }
});
onUnmounted(() => ro?.disconnect());
watch(count, async () => {
  await nextTick();
  syncScroll();
});
</script>

<template>
  <div v-if="lamps.length" class="lamp-rail-shell" :aria-label="t('work.miniStrip.totalStepsAria', { count: lamps.length })">
    <div ref="railBox" class="mini-rail-box lamp-scroll-box" @scroll="syncScroll">
      <div class="mini-rail" :class="{ 'fit-compact': lamps.length <= 5 }">
        <template v-for="(lamp, idx) in lamps" :key="lamp.id || idx">
          <span v-if="idx > 0" class="mini-wire" aria-hidden="true" />
          <div
            class="mini-node design-node"
            :class="[
              'kind-' + (lamp.kind || 'delivery'),
              { 'has-confirm': lamp.kind === 'action' || lamp.confirm },
            ]"
            :title="lampTitle(lamp, idx)"
          >
            <span class="mini-bead"><NavIcon v-if="lamp.kind === 'sub_order'" name="layers" :size="11" /><template v-else>{{ idx + 1 }}</template></span>
            <span class="mini-label">{{ lamp.label || t("work.unnamedStep") }}</span>
          </div>
        </template>
      </div>
    </div>
    <button
      v-if="canScrollLeft"
      type="button"
      class="rail-nudge left"
      :aria-label="t('work.miniStrip.scrollLeft')"
      @click.stop="nudge(-1)"
    >
      ‹
    </button>
    <button
      v-if="canScrollRight"
      type="button"
      class="rail-nudge right"
      :aria-label="t('work.miniStrip.scrollRight')"
      @click.stop="nudge(1)"
    >
      ›
    </button>
  </div>
</template>

<style scoped>
.lamp-rail-shell {
  position: relative;
}
.lamp-scroll-box {
  padding: 8px 0 4px;
  overflow-x: auto;
  scrollbar-width: thin;
  scrollbar-color: rgba(138, 120, 96, 0.28) transparent;
}
.lamp-scroll-box::-webkit-scrollbar {
  height: 3px;
}
.lamp-scroll-box::-webkit-scrollbar-thumb {
  background: rgba(138, 120, 96, 0.28);
  border-radius: 2px;
}
.lamp-scroll-box::-webkit-scrollbar-track {
  background: transparent;
}
.mini-node {
  width: 72px;
}
.mini-label {
  max-width: 70px;
}
.mini-bead {
  width: 24px;
  height: 24px;
  font-size: 11px;
}
.mini-wire {
  width: 16px;
  margin-top: 11px;
}
.mini-rail.fit-compact {
  min-width: 0;
  width: 100%;
  justify-content: space-between;
}
.mini-rail.fit-compact .mini-node {
  width: auto;
  flex: 0 1 72px;
  min-width: 0;
}
.mini-rail.fit-compact .mini-label {
  max-width: 100%;
}
.mini-rail.fit-compact .mini-wire {
  flex: 1 1 8px;
  width: auto;
  min-width: 4px;
  max-width: 24px;
}
.mini-node.design-node.has-confirm.kind-delivery .mini-bead {
  border-color: var(--confirm, #b86c0e);
  color: var(--confirm, #b86c0e);
}
.mini-node.design-node.has-confirm.kind-action .mini-bead {
  border-color: var(--confirm, #b86c0e);
  color: #f3d7ab;
}
.rail-nudge {
  position: absolute;
  top: 1px;
  bottom: 1px;
  width: 28px;
  border: 0;
  color: var(--muted);
  font-size: 16px;
  line-height: 1;
  display: grid;
  place-items: center;
  cursor: pointer;
  z-index: 2;
  transition: color 0.14s ease;
}
.rail-nudge:hover {
  color: var(--brand, #8a4b12);
}
.rail-nudge.left {
  left: 1px;
  border-radius: 11px 0 0 11px;
  padding-right: 6px;
  background: linear-gradient(90deg, #f7f3eb 55%, rgba(247, 243, 235, 0));
}
.rail-nudge.right {
  right: 1px;
  border-radius: 0 11px 11px 0;
  padding-left: 6px;
  background: linear-gradient(270deg, #f7f3eb 55%, rgba(247, 243, 235, 0));
}
</style>
