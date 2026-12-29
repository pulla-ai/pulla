<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref } from "vue";
import { api, type McpServiceInfo, type McpSubscription } from "../api";
import { t } from "../i18n";
import ConfirmButton from "./ConfirmButton.vue";
import SkillsPanel from "./skills/SkillsPanel.vue";
const McpDetail = defineAsyncComponent(() => import("./McpDetail.vue"));

const catalogOpen = ref(false);
const detailName = ref("");
const selectedSubscription = computed(() => subs.value.find((item) => item.service === detailName.value));
const selectedService = computed(() => selectedSubscription.value?.catalog || mcpCatalog.value.find((item) => item.name === detailName.value));
const tab = ref<"skills" | "mcp">("skills");
const subs = ref<McpSubscription[]>([]);
const mcpCatalog = ref<McpServiceInfo[]>([]);
const error = ref("");
const credForm = ref<Record<string, string>>({});

async function load() {
  error.value = "";
  try {
    subs.value = (await api.myMcp()).subscriptions;
    mcpCatalog.value = (await api.catalogMcp()).services;
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("admin.loadFailed");
  }
}

async function subscribe(service: McpServiceInfo) {
  const credentials: Record<string, string> = {};
  for (const field of service.auth_schema || []) {
    const value = credForm.value[`${service.name}:${field.key}`];
    if (value) credentials[field.key] = value;
  }
  try {
    await api.subscribeMcp({
      service: service.name,
      credentials: Object.keys(credentials).length ? credentials : undefined,
    });
    for (const field of service.auth_schema || []) delete credForm.value[`${service.name}:${field.key}`];
    await load();
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("mcp.subscribeFailed");
  }
}

async function unsubscribe(name: string) {
  await api.unsubscribeMcp(name);
  await load();
}

onMounted(load);
</script>

<template>
  <section class="page">
    <div class="page-head">
      <div>
        <h1 class="title">{{ t("mcp.capabilitiesTitle") }}</h1>
      </div>
    </div>
    <nav class="tabs" role="tablist" :aria-label="t('mcp.tabAria')">
      <button class="tab" :class="{ active: tab === 'skills' }" type="button" role="tab" @click="tab = 'skills'">{{ t("mcp.tabSkills") }}</button>
      <button class="tab" :class="{ active: tab === 'mcp' }" type="button" role="tab" @click="tab = 'mcp'">{{ t("mcp.tabMcp") }}</button>
    </nav>
    <p v-if="error" class="error">{{ error }}</p>

    <SkillsPanel v-if="tab === 'skills'" />

    <div v-else class="page-stack">
      <div class="section-block">
        <div class="section-head">
          <div>
            <h2 class="section-title">{{ t("mcp.mySubsTitle") }}</h2>
          </div>
        </div>
        <div v-if="!subs.length" class="card-block empty-card">{{ t("mcp.noSubs") }}</div>
        <div v-else class="list-surface cap-list">
          <article v-for="item in subs" :key="item.service" class="list-surface-row cap-row">
            <header class="cap-row-head">
              <div class="cap-row-ident">
                <h3 class="cap-row-title"><button class="resource-title" @click="detailName = item.service">{{ item.catalog.title || item.service }}</button></h3>
                <div class="entity-meta">
                  <span class="tag">{{ item.catalog.transport }}</span>
                  <span>{{ item.service }}</span>
                  <span class="dot-sep">·</span>
                  <span>{{ t("mcp.credLabel", { value: item.has_credentials ? item.credential_keys.join(t("admin.listSep")) : t("connector.notSet") }) }}</span>
                </div>
              </div>
              <span class="muted cap-row-count">{{ item.enabled ? t("mcp.subMetaEnabled", { count: item.catalog.tools?.length || 0 }) : t("mcp.subMetaDisabled", { count: item.catalog.tools?.length || 0 }) }}</span>
            </header>

            <p class="card-desc">{{ item.catalog.description || t("mcp.noServiceDesc") }}</p>

            <footer class="cap-row-foot">
              <div class="toolbar">
                <button class="btn soft compact" @click="detailName = item.service">{{ t("mcp.detailsAndAccess") }}</button>
                <ConfirmButton
                  :label="t('mcp.unsubscribeBtn')"
                  :confirm-text="t('mcp.confirmUnsubscribe')"
                  :cancel-text="t('admin.cancel')"
                  :message="t('mcp.unsubscribeConfirmMsg', { name: item.catalog.title || item.service })"
                  @confirm="unsubscribe(item.service)"
                />
              </div>
            </footer>
          </article>
        </div>
      </div>

      <div class="section-block catalog-section">
        <button class="catalog-toggle" :aria-expanded="catalogOpen" aria-controls="enterprise-mcp-catalog" @click="catalogOpen = !catalogOpen">
          <span><strong class="section-title">{{ t("mcp.poolTitle") }} <small>{{ mcpCatalog.length }}</small></strong></span>
          <span class="catalog-toggle-label">{{ catalogOpen ? t("admin.collapseSign") : t("admin.expandSign") }}</span>
        </button>
        <div v-if="catalogOpen" id="enterprise-mcp-catalog" class="catalog-content">
        <div v-if="!mcpCatalog.length" class="card-block empty-card">{{ t("skill.emptyCatalog") }}</div>
        <div v-else class="list-surface cap-list">
          <article v-for="item in mcpCatalog" :key="item.name" class="list-surface-row cap-row">
            <header class="cap-row-head">
              <div class="cap-row-ident">
                <h3 class="cap-row-title"><button class="resource-title" @click="detailName = item.name">{{ item.title || item.name }}</button></h3>
                <div class="entity-meta">
                  <span class="tag">{{ item.transport }}</span>
                  <span>{{ item.name }}</span>
                </div>
              </div>
              <span class="muted cap-row-count">{{ t("mcp.toolCount", { count: item.tools?.length || 0 }) }}</span>
            </header>
            <p class="card-desc">{{ item.description || t("admin.noDescription") }}</p>
            <div v-for="field in item.auth_schema" :key="field.key" class="field" style="margin: 0; max-width: 360px">
              {{ field.label || field.key }}
              <input
                v-model="credForm[`${item.name}:${field.key}`]"
                type="password"
                autocomplete="off"
                :placeholder="field.label || field.key"
              />
            </div>
            <footer class="cap-row-foot">
              <div class="toolbar">
                <button class="btn ghost compact" @click="detailName = item.name">{{ t("admin.viewDetail") }}</button>
                <button class="btn primary compact" type="button" @click="subscribe(item)">{{ subs.some((sub) => sub.service === item.name) ? t("mcp.updateSubBtn") : t("mcp.subscribeBtn") }}</button>
              </div>
            </footer>
          </article>
        </div>
        </div>
      </div>
    </div>
    <McpDetail v-if="selectedService" :service="selectedService" :subscription="selectedSubscription" @close="detailName = ''" @changed="load" />
  </section>
</template>

<style scoped>
.cap-row { display: grid; gap: 8px; }
.cap-row-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px 12px; flex-wrap: wrap; }
.cap-row-ident { display: flex; align-items: center; gap: 6px 10px; flex-wrap: wrap; min-width: 0; flex: 1 1 auto; }
.cap-row-title { margin: 0; font-size: 15px; font-weight: 600; line-height: 1.35; }
.cap-row-count { font-size: 12px; white-space: nowrap; }
.cap-row-foot { display: flex; align-items: center; justify-content: flex-end; gap: 8px; padding-top: 2px; }
.card-desc { margin: 0; max-width: 72ch; font-size: 13px; line-height: 1.55; color: var(--muted); }
</style>
