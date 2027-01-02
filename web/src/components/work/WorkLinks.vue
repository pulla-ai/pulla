<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { RouterLink } from "vue-router";
import type { WorkLinkItem } from "../../api";
import { t } from "../../i18n";
import { localizeOrderNext } from "../../utils/workStepDisplay";

const props = defineProps<{ links: WorkLinkItem[] }>();
const expanded = ref(false);
const valid = computed(() => props.links.filter(link =>
  link?.order_id && (link.url?.startsWith("/chat/") || link.url?.startsWith("/ledger?"))));
const visible = computed(() => expanded.value ? valid.value : valid.value.filter(link => !link.earlier).slice(0, 3));
watch(() => props.links[0]?.order_id, () => { expanded.value = false; });
</script>

<template>
  <section v-if="valid.length" class="work-links-card" :aria-label="t('chat.workLinksHeading')">
    <div class="work-links-head">{{ t("chat.workLinksHeading") }}</div>
    <div v-for="(link, i) in visible" :key="link.kind + ':' + link.order_id">
      <div v-if="link.earlier && !visible[i-1]?.earlier" class="work-links-head earlier">{{ t("chat.earlierOrders") }}</div>
      <div class="work-link-row">
        <div class="work-link-meta">
          <div class="work-link-title">
            <strong>{{ link.subject || link.title || link.order_id.slice(0, 8) }}</strong>
            <code class="work-link-id">{{ link.order_id.slice(0, 8) }}</code>
            <span v-if="link.step" class="tag">{{ link.step }}</span>
          </div>
          <p v-if="link.next" class="work-link-next muted">{{ localizeOrderNext(link.next) }}</p>
        </div>
        <RouterLink class="btn soft compact" :to="link.url">{{ t("chat.backToOrder") }}</RouterLink>
      </div>
    </div>
    <button v-if="expanded || valid.length > visible.length" type="button" class="link-btn"
      :aria-expanded="expanded" @click="expanded = !expanded">
      {{ expanded ? t("chat.collapseOrders") : t("chat.moreOrders", { count: valid.length - visible.length }) }}
    </button>
  </section>
</template>

<style scoped>
.work-links-card {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #faf7f2;
  border: 1px solid #e7e1d6;
  display: grid;
  gap: 8px;
}
.work-links-head {
  font-size: 11.5px;
  font-weight: 600;
  color: #6e685f;
}
.work-link-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #ffffff;
  border: 1px solid #efeae0;
}
.work-link-meta {
  min-width: 0;
  flex: 1 1 auto;
}
.work-link-title {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 13px;
}
.work-link-id {
  font-size: 11px;
  color: #6e685f;
  background: #f3eee5;
  padding: 1px 5px;
  border-radius: 4px;
}
.work-link-next {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.45;
}
.work-links-card { overflow-wrap: anywhere; grid-template-columns: minmax(0, 1fr); }
.work-link-row { flex-wrap: wrap; }
.work-link-meta { flex-basis: 155px; }
.work-link-row .btn { flex: none; text-decoration: none; }
.work-link-next { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
.earlier { margin-bottom: 8px; }
</style>
