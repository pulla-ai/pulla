<script setup lang="ts">
import { t } from "../../i18n";

defineProps<{ requests?: Record<string, any>[]; logs?: string; trace?: string }>();

function statusTone(code: unknown): string {
  const n = Number(code);
  if (!Number.isFinite(n)) return "";
  if (n >= 200 && n < 300) return "ok";
  if (n >= 400) return "bad";
  return "warn";
}
</script>

<template>
  <div v-if="requests?.length || logs || trace" class="diag-stack">
    <details v-if="requests?.length" class="diag-card" open>
      <summary class="diag-head">
        <strong>{{ t("connector.requestPreviewTitle") }}</strong>
        <span class="tag">{{ requests.length }}</span>
      </summary>
      <div class="diag-list">
        <article v-for="(r, i) in requests" :key="i" class="req-item">
          <div class="req-line">
            <span class="method-pill">{{ r.method }}</span>
            <code class="req-url">{{ r.url }}</code>
          </div>
          <div v-if="r.status_code != null || r.latency_ms != null" class="req-meta">
            <span v-if="r.status_code != null" class="status-pill" :class="statusTone(r.status_code)">
              HTTP {{ r.status_code }}
            </span>
            <span v-if="r.latency_ms != null" class="muted">{{ r.latency_ms }} ms</span>
          </div>
          <pre v-if="r.params && Object.keys(r.params).length" class="diag-pre">{{ JSON.stringify(r.params, null, 2) }}</pre>
          <pre v-if="r.payload != null" class="diag-pre">{{ JSON.stringify(r.payload, null, 2) }}</pre>
        </article>
      </div>
    </details>

    <section v-if="logs" class="diag-card diag-logs">
      <div class="diag-head">
        <strong>{{ t("connector.author.debug") }}</strong>
      </div>
      <pre class="diag-pre">{{ logs }}</pre>
    </section>

    <section v-if="trace" class="diag-card diag-trace" role="alert">
      <div class="diag-head">
        <strong>{{ t("connector.author.trace") }}</strong>
      </div>
      <pre class="diag-pre trace-pre">{{ trace }}</pre>
    </section>
  </div>
</template>

<style scoped>
.diag-stack, .diag-card, .req-item, .diag-list, .diag-pre { min-width: 0; max-width: 100%; }
.diag-stack {
  display: grid;
  gap: 12px;
  margin: 14px 0;
}
.diag-card {
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--paper, #faf7f2);
  padding: 10px 12px;
}
.diag-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
  cursor: pointer;
}
.diag-logs .diag-head,
.diag-trace .diag-head {
  cursor: default;
  margin-bottom: 8px;
}
.diag-list {
  display: grid;
  gap: 10px;
  margin-top: 10px;
}
.req-item {
  padding: 10px;
  border-radius: 9px;
  background: #fff;
  border: 1px solid #ece5d8;
  display: grid;
  gap: 6px;
}
.req-line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}
.method-pill {
  flex: 0 0 auto;
  font-size: 11px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 6px;
  background: #f2ebe0;
  color: #5e4427;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.req-url {
  font-size: 12px;
  overflow-wrap: anywhere;
  color: var(--ink);
}
.req-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}
.status-pill {
  font-size: 11.5px;
  font-weight: 600;
  padding: 1px 8px;
  border-radius: 999px;
  background: #ece8e0;
  color: var(--ink);
}
.status-pill.ok {
  background: #e6f3eb;
  color: #246134;
}
.status-pill.warn {
  background: #fbf1df;
  color: #8a4b12;
}
.status-pill.bad {
  background: #fbeae9;
  color: #9e2d24;
}
.diag-pre {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid #ece5d8;
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.diag-trace {
  background: #fdf3f2;
  border-color: #e6b8b3;
}
.diag-trace .diag-head strong {
  color: #8a2c24;
}
.trace-pre {
  background: #fffafa;
  border-color: #efc9c5;
  color: #7c231c;
}
</style>
