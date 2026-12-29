<script setup lang="ts">
import { ref, watch } from "vue";
import { request } from "../../api";
import { t } from "../../i18n";
import NavIcon from "../NavIcon.vue";
import type { WorkCard } from "../../workApi";

const props = defineProps<{ card: WorkCard; sessionId: string }>();
const emit = defineEmits<{
  saved: [info: { slot: string; environment: string; keys: string[]; retest?: string[]; changed_keys?: string[] }];
  dismiss: [];
}>();

const values = ref<Record<string, string>>({});
const extraKey = ref("");
const extraVal = ref("");
const busy = ref(false);
const error = ref("");

watch(
  () => props.card.id,
  () => {
    const c = props.card;
    const next: Record<string, string> = {};
    for (const k of c.keys || ["token"]) next[k] = "";
    values.value = next;
    extraKey.value = "";
    extraVal.value = "";
    error.value = "";
  },
  { immediate: true },
);

async function submit() {
  const env = props.card.environment === "prod" ? "prod" : "test";
  const slot = String(props.card.slot || "").trim();
  if (!slot || busy.value) return;
  const payload: Record<string, string> = {};
  for (const [k, v] of Object.entries(values.value)) {
    if (v.trim()) payload[k] = v.trim();
  }
  if (extraKey.value.trim() && extraVal.value.trim()) {
    payload[extraKey.value.trim()] = extraVal.value.trim();
  }
  if (!Object.keys(payload).length) {
    error.value = t("work.cred.atLeastOne");
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const res = await request<{ environment: string; name: string; keys: string[]; retest?: string[]; changed_keys?: string[] }>(
      `/api/work/credentials/${env}/${encodeURIComponent(slot)}?session_id=${encodeURIComponent(props.sessionId)}`,
      { method: "PUT", body: JSON.stringify(payload) },
    );
    values.value = {};
    extraKey.value = "";
    extraVal.value = "";
    emit("saved", { ...res, slot: res.name });
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    busy.value = false;
  }
}

async function dismiss() {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await request(`/api/work/open/cancel`, {
      method: "POST",
      body: JSON.stringify({ session_id: props.sessionId, card_id: props.card.id }),
    });
    emit("dismiss");
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="cred-card" role="region" :aria-label="t('work.cred.regionLabel')">
    <header class="cred-head">
      <div>
        <strong class="cred-title"><NavIcon name="lock" :size="14" />{{ card.title || t("work.cred.defaultTitle") }}</strong>
        <span class="pill" :class="card.environment === 'prod' ? 'published' : 'draft'" style="margin-left: 8px">
          {{ card.environment === "prod" ? t("work.cred.envProd") : t("work.cred.envTest") }} · {{ card.slot }}
        </span>
        <small class="muted">{{ t(busy ? "work.cred.pending" : card.configured_keys?.length ? "work.cred.configured" : "work.cred.missing") }}</small>
      </div>
      <button type="button" class="btn ghost compact" :disabled="busy" @click="dismiss">{{ t("work.cred.dismiss") }}</button>
    </header>
    <p class="muted" style="margin: 4px 0 10px; font-size: 12.5px">
      {{ card.description || t("work.cred.defaultDesc") }}
    </p>
    <p v-if="card.configured_keys?.length" class="muted" style="margin: 0 0 8px; font-size: 12px">
      {{ t("work.cred.configuredKeys") }}<code>{{ card.configured_keys.join(", ") }}</code>{{ t("work.cred.keepBlankHint") }}
    </p>
    <div class="cred-fields">
      <label v-for="k in card.keys || ['token']" :key="k" class="field">
        <span>{{ k }}</span>
        <input
          v-model="values[k]"
          type="password"
          autocomplete="new-password"
          :placeholder="t('work.cred.valuePlaceholder', { key: k })"
        />
      </label>
      <div class="cred-extra">
        <input v-model="extraKey" :placeholder="t('work.cred.extraKeyPlaceholder')" />
        <input v-model="extraVal" type="password" autocomplete="new-password" :placeholder="t('work.cred.extraValPlaceholder')" />
      </div>
    </div>
    <p v-if="error" class="error" style="margin: 8px 0 0">{{ error }}</p>
    <footer class="cred-foot">
      <button type="button" class="btn primary sm" :disabled="busy" @click="submit">
        {{ busy ? t("work.cred.saving") : t("work.cred.save") }}
      </button>
    </footer>
  </section>
</template>

<style scoped>
.cred-card {
  margin: 0 18px 12px;
  padding: 14px 16px;
  border: 1.5px solid var(--seal, #9a6b32);
  border-radius: 12px;
  background: var(--card);
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.05);
}
.cred-title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.cred-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.cred-fields {
  display: grid;
  gap: 8px;
}
.cred-extra {
  display: grid;
  grid-template-columns: 1fr 1.4fr;
  gap: 8px;
}
.cred-foot {
  margin-top: 10px;
  display: flex;
  justify-content: flex-end;
}
</style>
