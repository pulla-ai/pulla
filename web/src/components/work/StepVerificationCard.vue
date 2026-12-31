<script setup lang="ts">
import { formatTime, formatTimeWithZone } from "../../api";
import { t } from "../../i18n";
import type { StepVerification } from "../../workApi";

defineProps<{
  verification?: StepVerification | null;
}>();

function actorLabel(by?: string): string {
  if (!by) return "—";
  if (by === "admin") return t("work.track.actorAdmin");
  return by;
}
</script>

<template>
  <div v-if="verification?.source === 'manual_verification'" class="verify-card manual" role="note">
    <div class="verify-head">
      <strong>{{ t("work.track.manualVerifyTitle") }}</strong>
      <span class="verify-pill manual">{{ t("work.track.noApiReceiptTag") }}</span>
    </div>
    <dl class="verify-kv">
      <dt>{{ t("work.track.verifyBy") }}</dt>
      <dd>{{ actorLabel(verification.verified_by) }}</dd>
      <template v-if="verification.verified_at">
        <dt>{{ t("work.track.verifyAt") }}</dt>
        <dd :title="formatTimeWithZone(verification.verified_at)">{{ formatTime(verification.verified_at) }}</dd>
      </template>
      <template v-if="verification.note">
        <dt>{{ t("work.track.verifyNote") }}</dt>
        <dd>{{ verification.note }}</dd>
      </template>
      <template v-if="verification.request_id">
        <dt>{{ t("work.track.requestIdLabel") }}</dt>
        <dd><code>{{ verification.request_id }}</code></dd>
      </template>
    </dl>
  </div>
  <div
    v-else-if="verification?.source === 'external_api' && (verification.request_id || verification.external_ref)"
    class="verify-card api"
  >
    <div class="verify-head">
      <strong>{{ t("work.track.apiReceiptTitle") }}</strong>
      <span v-if="verification.external_ref" class="verify-pill api">
        {{ t("work.track.externalRefLabel") }}: {{ verification.external_ref }}
      </span>
    </div>
    <dl v-if="verification.request_id" class="verify-kv">
      <dt>{{ t("work.track.requestIdLabel") }}</dt>
      <dd><code>{{ verification.request_id }}</code></dd>
    </dl>
  </div>
</template>

<style scoped>
.verify-card {
  margin: 8px 0;
  padding: 9px 11px;
  border-radius: 9px;
  font-size: 12px;
  line-height: 1.5;
}
.verify-card.manual {
  background: #fdf6ea;
  border: 1px solid #e7c894;
  color: #5c340b;
}
.verify-card.api {
  background: #eef6f1;
  border: 1px solid #c5e0ce;
  color: #1f4f32;
}
.verify-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 4px;
}
.verify-pill {
  display: inline-block;
  padding: 1px 7px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 500;
}
.verify-pill.manual {
  background: #f5dfbb;
  color: #7a420d;
}
.verify-pill.api {
  background: #d8eddf;
  color: #1f5c38;
}
.verify-kv {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 10px;
  margin: 0;
}
.verify-kv dt {
  opacity: 0.78;
  white-space: nowrap;
}
.verify-kv dd {
  margin: 0;
  overflow-wrap: anywhere;
}
.verify-kv code {
  font-size: 11px;
}
</style>
