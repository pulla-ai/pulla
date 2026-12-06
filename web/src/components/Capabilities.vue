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
        <p>{{ t("mcp.capabilitiesSubtitle") }}</p>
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
            <p class="section-sub">{{ t("mcp.mySubsSub") }}</p>
          </div>
        </div>
        <div v-if="!subs.length" class="card-block empty-card">{{ t("mcp.noSubs") }}</div>
        <div v-else class="lamp-card-grid">
          <article v-for="item in subs" :key="item.service" class="entity-card static-card">
            <header class="entity-head">
              <div class="entity-title-wrap">
                <h3 class="entity-title"><button class="resource-title" @click="detailName = item.service">{{ item.catalog.title || item.service }}</button></h3>
                <div class="entity-meta">
                  <span>{{ item.service }}</span>
                  <span class="dot-sep">·</span>
                  <span>{{ t("mcp.credLabel", { value: item.has_credentials ? item.credential_keys.join(t("admin.listSep")) : t("connector.notSet") }) }}</span>
                </div>
              </div>
              <span class="tag">{{ item.catalog.transport }}</span>
            </header>

            <p class="card-desc">{{ item.catalog.description || t("mcp.noServiceDesc") }}</p>
            <p class="muted" style="font-size: 12px; margin: 0">{{ item.enabled ? t("mcp.subMetaEnabled", { count: item.catalog.tools?.length || 0 }) : t("mcp.subMetaDisabled", { count: item.catalog.tools?.length || 0 }) }}</p>

            <footer class="entity-foot">
              <button class="btn soft compact" @click="detailName = item.service">{{ t("mcp.detailsAndAccess") }}</button>
              <ConfirmButton
                :label="t('mcp.unsubscribeBtn')"
                :confirm-text="t('mcp.confirmUnsubscribe')"
                :cancel-text="t('admin.cancel')"
                :message="t('mcp.unsubscribeConfirmMsg', { name: item.catalog.title || item.service })"
                @confirm="unsubscribe(item.service)"
              />
            </footer>
          </article>
        </div>
      </div>

      <div class="section-block catalog-section">
        <button class="catalog-toggle" :aria-expanded="catalogOpen" aria-controls="enterprise-mcp-catalog" @click="catalogOpen = !catalogOpen">
          <span><strong class="section-title">{{ t("mcp.poolTitle") }} <small>{{ mcpCatalog.length }}</small></strong><span class="section-sub">{{ t("mcp.catalogSub") }}</span></span>
          <span class="catalog-toggle-label">{{ catalogOpen ? t("admin.collapseSign") : t("admin.expandSign") }}</span>
        </button>
        <div v-if="catalogOpen" id="enterprise-mcp-catalog" class="catalog-content">
        <div v-if="!mcpCatalog.length" class="card-block empty-card">{{ t("skill.emptyCatalog") }}</div>
        <div v-else class="lamp-card-grid">
          <article v-for="item in mcpCatalog" :key="item.name" class="entity-card static-card">
            <header class="entity-head">
              <div class="entity-title-wrap">
                <h3 class="entity-title"><button class="resource-title" @click="detailName = item.name">{{ item.title || item.name }}</button></h3>
                <div class="entity-meta">{{ item.name }}</div>
              </div>
              <span class="tag">{{ item.transport }}</span>
            </header>
            <p class="card-desc">{{ item.description || t("admin.noDescription") }}</p>
            <p class="muted" style="font-size: 12px; margin: 0">
              {{ t("mcp.toolCount", { count: item.tools?.length || 0 }) }}
            </p>
            <div v-for="field in item.auth_schema" :key="field.key" class="field" style="margin: 0">
              {{ field.label || field.key }}
              <input
                v-model="credForm[`${item.name}:${field.key}`]"
                type="password"
                autocomplete="off"
                :placeholder="field.label || field.key"
              />
            </div>
            <footer class="entity-foot">
              <button class="btn ghost compact" @click="detailName = item.name">{{ t("admin.viewDetail") }}</button>
              <button class="btn primary compact" type="button" @click="subscribe(item)">{{ subs.some((sub) => sub.service === item.name) ? t("mcp.updateSubBtn") : t("mcp.subscribeBtn") }}</button>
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
.static-card { cursor: default; }
.static-card:hover { transform: none; }
.card-desc { margin: 0; font-size: 13px; line-height: 1.55; color: var(--muted); }
</style>
