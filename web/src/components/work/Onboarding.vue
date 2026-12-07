<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { request } from "../../api";
import { t } from "../../i18n";

type Guide = {
  visible: boolean;
  model_ok?: boolean;
  started?: boolean;
};

const router = useRouter();
const state = ref<Guide>({ visible: false });
const collapsed = ref(false);
const busy = ref(false);
const error = ref("");

const doneCount = computed(() => Number(!!state.value.model_ok) + Number(!!state.value.started));

async function load() {
  state.value = await request<Guide>("/api/onboarding/status");
}
onMounted(() => {
  load().catch(() => {});
});

async function act(op: "dismiss" | "start") {
  if (busy.value) return false;
  error.value = "";
  busy.value = true;
  try {
    state.value = await request<Guide>("/api/onboarding", {
      method: "POST",
      body: JSON.stringify({ op }),
    });
    return true;
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("onboarding.actionFailed");
    return false;
  } finally {
    busy.value = false;
  }
}

async function start(path: string) {
  if (await act("start")) await router.push(path);
}
</script>

<template>
  <section v-if="state.visible" class="card-block guide">
    <header class="guide-head">
      <div class="guide-head-main">
        <div class="guide-title-row">
          <h2 class="guide-title">{{ t("onboarding.title") }}</h2>
          <span class="guide-progress" :class="{ complete: doneCount === 2 }">
            {{ t("onboarding.progress", { done: doneCount }) }}
          </span>
        </div>
        <p v-if="!collapsed" class="guide-subtitle">{{ t("onboarding.subtitle") }}</p>
      </div>
      <div class="guide-head-actions">
        <button class="btn ghost compact" type="button" @click="collapsed = !collapsed">
          {{ collapsed ? t("onboarding.expand") : t("onboarding.collapse") }}
        </button>
        <button class="btn ghost compact" type="button" :disabled="busy" @click="act('dismiss')">
          {{ t("onboarding.skip") }}
        </button>
      </div>
    </header>

    <div v-if="!collapsed" class="guide-body">
      <article class="guide-step" :class="{ done: state.model_ok }">
        <div class="step-head">
          <span class="step-num" :class="{ done: state.model_ok }">{{ state.model_ok ? "✓" : "01" }}</span>
          <h3 class="step-title">{{ t("onboarding.step1Title") }}</h3>
          <span v-if="state.model_ok" class="step-badge">{{ t("onboarding.verified") }}</span>
        </div>
        <p class="step-desc">{{ t("onboarding.step1Desc") }}</p>
        <div class="step-foot">
          <RouterLink class="btn primary compact step-link-btn" to="/admin/settings?tab=model">
            {{ t("onboarding.configureModel") }}
          </RouterLink>
        </div>
      </article>

      <article class="guide-step" :class="{ done: state.started }">
        <div class="step-head">
          <span class="step-num" :class="{ done: state.started }">{{ state.started ? "✓" : "02" }}</span>
          <h3 class="step-title">{{ t("onboarding.step2Title") }}</h3>
        </div>
        <p class="step-desc">{{ t("onboarding.step2Desc") }}</p>
        <div class="step-foot step-foot-row">
          <button class="btn compact" type="button" :disabled="busy" @click="start('/admin/templates')">
            {{ t("onboarding.designTemplates") }}
          </button>
          <button class="btn compact" type="button" :disabled="busy" @click="start('/admin/connectors')">
            {{ t("onboarding.connectEnterprise") }}
          </button>
        </div>
      </article>
    </div>

    <p v-if="error" class="error guide-error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.guide {
  margin: 0 0 18px;
  padding: 20px 22px;
}
.guide-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.guide-head-main {
  min-width: 0;
}
.guide-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.guide-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--ink);
  letter-spacing: 0.01em;
}
.guide-progress {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
  color: var(--muted);
  background: var(--seal-soft);
}
.guide-progress.complete {
  color: var(--good);
  background: rgba(37, 108, 66, 0.1);
}
.guide-subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--muted);
}
.guide-head-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.guide-body {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
  margin-top: 16px;
}

.guide-step {
  display: flex;
  flex-direction: column;
  min-width: 0;
  padding: 16px 18px;
  border-radius: 12px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  transition: border-color 0.15s ease, background 0.15s ease;
}
.guide-step.done {
  border-color: rgba(37, 108, 66, 0.28);
}

.step-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.step-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--seal);
  background: var(--seal-soft);
  flex-shrink: 0;
}
.step-num.done {
  color: #fff;
  background: var(--good);
}
.step-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
  line-height: 1.35;
}
.step-badge {
  margin-left: auto;
  font-size: 11px;
  font-weight: 500;
  color: var(--good);
  background: rgba(37, 108, 66, 0.1);
  padding: 1px 7px;
  border-radius: 999px;
  white-space: nowrap;
}

.step-desc {
  margin: 0 0 16px;
  font-size: 13px;
  color: var(--muted);
  line-height: 1.6;
}

.step-foot {
  margin-top: auto;
  padding-top: 4px;
  display: flex;
  align-items: center;
}
.step-foot-row {
  flex-wrap: wrap;
  gap: 8px;
}
.step-link-btn {
  display: inline-flex;
  align-items: center;
  text-decoration: none;
}
.guide-error {
  margin: 12px 0 0;
}

@media (max-width: 820px) {
  .guide-body {
    grid-template-columns: 1fr;
  }
  .guide-head {
    flex-wrap: wrap;
  }
}
</style>
