<script setup lang="ts">
import { ref, watch } from "vue";
import { formatTime, request } from "../api";
import { t } from "../i18n";
const props = defineProps<{ grantId: string }>();
type Card = {
  target: string;
  label: string;
  last_client: string;
  expires_at: string;
  approved: boolean;
};
const card = ref<Card>(),
  error = ref(""),
  busy = ref(false);
async function load(approve = false) {
  busy.value = true;
  error.value = "";
  try {
    card.value = await request<Card>(
      "/api/me/mcp-cards/" + encodeURIComponent(props.grantId),
      approve
        ? { method: "POST", body: JSON.stringify({ approve: true }) }
        : {},
    );
  } catch (e) {
    error.value = String(e);
  } finally {
    busy.value = false;
  }
}
watch(
  () => props.grantId,
  () => {
    card.value = undefined;
    void load();
  },
  { immediate: true },
);
</script>
<template>
  <section class="page page-narrow">
    <h1 class="page-title">{{ t("mcpAccess.cardAuthTitle") }}</h1>
    <section v-if="card" class="card-block">
      <h2 class="card-title">{{ JSON.parse(card.target).join(" · ") }}</h2>
      <p>
        {{
          card.last_client
            ? t("mcpAccess.cardAuthDescClient", {
                label: card.label || t("mcpAccess.cardDefaultCredential"),
                client: card.last_client,
                time: formatTime(card.expires_at, undefined, true),
              })
            : t("mcpAccess.cardAuthDesc", {
                label: card.label || t("mcpAccess.cardDefaultCredential"),
                time: formatTime(card.expires_at, undefined, true),
              })
        }}
      </p>
      <p v-if="card.approved" role="status">
        {{ t("mcpAccess.cardApproved") }}
      </p>
      <button v-else class="btn primary" :disabled="busy" @click="load(true)">
        {{ t("mcpAccess.cardApproveBtn") }}
      </button>
    </section>
    <p v-if="error" role="alert" class="error">{{ error }}</p>
  </section>
</template>
