<script setup lang="ts">
import { domainText, visibleTemplateTags } from "../../workApi";
import TemplateAccess from "../TemplateAccess.vue";
import MiniLampStrip from "../work/MiniLampStrip.vue";
import { computed, onMounted, onUnmounted, ref } from "vue";
import { useRouter } from "vue-router";
import { api, formatShortTime, formatTimeWithZone, type TemplateSummary } from "../../api";
import { t } from "../../i18n";
import { designSession } from "../../workApi";
import NavIcon from "../NavIcon.vue";

const emit = defineEmits<{ open: [id: string] }>();
const router = useRouter();

const manageImplementations = ref(false);
const items = ref<TemplateSummary[]>([]);
const error = ref("");
const notice = ref("");
const loading = ref(false);
const busyId = ref("");
const statusFilter = ref<"all" | "published" | "draft" | "disabled">("all");
const openMenuId = ref("");
const menuAbove = ref(false);
const confirmDeleteId = ref("");
const importInput = ref<HTMLInputElement | null>(null);



const counts = computed(() => ({
  all: items.value.length,
  published: items.value.filter((i) => i.status === "published").length,
  draft: items.value.filter((i) => i.status === "draft").length,
  disabled: items.value.filter((i) => i.status === "disabled").length,
}));

const query = ref(""), tag = ref(""), editingAccess = ref<TemplateSummary>();
const featureFilter = ref<"" | "external" | "confirm" | "delivery">("");
function toggleFeature(f: "external" | "confirm" | "delivery") {
  featureFilter.value = featureFilter.value === f ? "" : f;
}
const tags = computed(() => [...new Set(items.value.flatMap(item => item.tags || []))]);
const filtered = computed(() => {
  return items.value.filter(i => (statusFilter.value === "all" || i.status === statusFilter.value) &&
    (!tag.value || i.tags?.includes(tag.value)) &&
    (!featureFilter.value ||
      (featureFilter.value === "external" && i.lamps?.some(l => l.kind === "capture" || l.kind === "action")) ||
      (featureFilter.value === "confirm" && i.lamps?.some(l => l.confirm || l.kind === "action")) ||
      (featureFilter.value === "delivery" && i.lamps?.some(l => l.kind === "delivery"))) &&
    [i.title, i.kind, i.domain, domainText(i.domain), ...(i.tags || [])].join(" ").toLowerCase().includes(query.value.trim().toLowerCase()));
});

async function load() {
  loading.value = true;
  error.value = "";
  try {
    items.value = (await api.listTemplates()).templates;
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("studio.list.loadFailed");
  } finally {
    loading.value = false;
  }
}

async function openDesign(tid?: string, version?: number, friction = false) {
  openMenuId.value = "";
  error.value = "";
  try {
    if (tid) emit("open", tid);
    await router.push(await designSession(tid, version, friction));
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  }
}

function openVersions(item: TemplateSummary) {
  openMenuId.value = "";
  void router.push(`/admin/templates/${item.id}/versions`);
}

function displayTemplateTitle(title?: string | null): string {
  if (!title || title === "\u672a\u547d\u540d\u6a21\u677f") return t("studio.common.untitledTemplate");
  return title;
}

function structureSummary(item: TemplateSummary): string {
  const steps = item.lamps?.length || 0;
  const routes = item.route_count || 0;
  const stepText = steps === 1 ? t("studio.list.stepSingle") : t("studio.list.stepPlural", { count: steps });
  const routeText = routes === 1 ? t("studio.list.routeSingle") : t("studio.list.routePlural", { count: routes });
  const orderText = t("studio.list.orderStats", { archived: item.archived_count || 0, active: item.active_count || 0 });
  return `${stepText} · ${routeText} · ${orderText}`;
}

async function duplicate(item: TemplateSummary) {
  openMenuId.value = "";
  busyId.value = item.id;
  error.value = "";
  notice.value = "";
  try {
    const created = await api.duplicateTemplate(item.id);
    await load();
    notice.value = t("studio.list.duplicatedNotice", { title: created.title });
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("studio.list.duplicateFailed");
  } finally {
    busyId.value = "";
  }
}

async function exportPack(item: TemplateSummary) {
  openMenuId.value = "";
  error.value = "";
  try {
    const data = await api.exportTemplate(item.id);
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${item.kind || item.id}.pulla-template.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("studio.list.exportFailed");
  }
}

async function onImportFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  error.value = "";
  notice.value = "";
  try {
    const text = await file.text();
    let declaration: any = text;
    try {
      declaration = JSON.parse(text);
    } catch {
      if (file.name.toLowerCase().endsWith(".json")) {
        error.value = t("studio.list.importJsonInvalid");
        return;
      }
      /* Non-.json extension: let backend try YAML parsing. */
    }
    const created = await api.importTemplatePack(declaration);
    await load();
    notice.value = t("studio.list.importedNotice", { title: created.title });
    await openDesign(created.id);
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("studio.list.importFailed");
  }
}

async function toggleStatus(item: TemplateSummary) {
  openMenuId.value = "";
  busyId.value = item.id;
  error.value = "";
  notice.value = "";
  try {
    const updated =
      item.status === "published" ? await api.disableTemplate(item.id) : await api.enableTemplate(item.id);
    items.value = items.value.map((row) => (row.id === item.id ? updated : row));
    notice.value =
      updated.status === "published"
        ? t("studio.list.enabledNotice", { title: updated.title })
        : t("studio.list.disabledNotice", { title: updated.title });
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("studio.list.actionFailed");
  } finally {
    busyId.value = "";
  }
}

async function remove(item: TemplateSummary) {
  openMenuId.value = "";
  confirmDeleteId.value = "";
  const name = displayTemplateTitle(item.title);
  const count = item.order_count || 0;
  busyId.value = item.id;
  error.value = "";
  notice.value = "";
  try {
    const res = await api.deleteTemplate(item.id);
    items.value = items.value.filter((row) => row.id !== item.id);
    notice.value =
      res.mode === "archived"
        ? t("studio.list.archivedNotice", { name, count: res.order_count || count })
        : t("studio.list.deletedNotice", { name });
  } catch (err) {
    error.value = err instanceof Error ? err.message : t("studio.list.deleteFailed");
  } finally {
    busyId.value = "";
  }
}

function badgeOf(item: TemplateSummary): { cls: string; text: string } {
  if (item.status === "published") return { cls: "done", text: t("studio.list.badgePublished", { version: item.current_version ?? 1 }) };
  if (item.status === "disabled") {
    return {
      cls: "disabled",
      text: item.current_version
        ? t("studio.list.badgeDisabledVersion", { version: item.current_version })
        : t("studio.list.badgeDisabled"),
    };
  }
  return { cls: "draft", text: t("studio.list.badgeDraft") };
}

function toggleMenu(id: string, event: MouseEvent) {
  const { bottom } = (event.currentTarget as HTMLElement).getBoundingClientRect();
  menuAbove.value = window.innerHeight - bottom < Math.min(340, window.innerHeight / 2);
  confirmDeleteId.value = "";
  openMenuId.value = openMenuId.value === id ? "" : id;
}

function onDocClick(event: MouseEvent) {
  if (!openMenuId.value) return;
  const target = event.target as HTMLElement | null;
  if (!target?.closest(".card-menu-wrap")) {
    openMenuId.value = "";
    confirmDeleteId.value = "";
  }
}

onMounted(() => {
  void api.me().then(me => manageImplementations.value = me.is_admin).catch(() => {});
  void load();
  document.addEventListener("mousedown", onDocClick);
});
onUnmounted(() => {
  document.removeEventListener("mousedown", onDocClick);
});
</script>

<template>
  <section class="page templates-page">
    <div class="page-head">
      <div>
        <h1 class="title">{{ t("studio.list.title") }}</h1>
      </div>
      <div class="toolbar">
        <input ref="importInput" type="file" accept=".json,.yaml,.yml" hidden @change="onImportFile" />
        <button v-if="manageImplementations" class="btn ghost" type="button" @click="importInput?.click()">{{ t("studio.list.importBtn") }}</button>
        <button class="btn primary" type="button" @click="openDesign()">{{ t("studio.list.newBtn") }}</button>
      </div>
    </div>

    <TemplateAccess v-if="editingAccess" :title="editingAccess.title" :path="'/api/templates/'+editingAccess.id+'/access'" @close="editingAccess=undefined" @saved="load" />
    <div v-if="items.length" class="templates-toolbar">
      <div class="segmented" role="tablist" :aria-label="t('studio.list.filterAria')">
        <button
          type="button"
          class="seg-btn"
          :class="{ active: statusFilter === 'all' }"
          @click="statusFilter = 'all'"
        >
          {{ t("studio.list.filterAll", { count: counts.all }) }}
        </button>
        <button
          type="button"
          class="seg-btn"
          :class="{ active: statusFilter === 'published' }"
          @click="statusFilter = 'published'"
        >
          {{ t("studio.list.filterPublished", { count: counts.published }) }}
        </button>
        <button
          type="button"
          class="seg-btn"
          :class="{ active: statusFilter === 'draft' }"
          @click="statusFilter = 'draft'"
        >
          {{ t("studio.list.filterDraft", { count: counts.draft }) }}
        </button>
        <button
          v-if="counts.disabled"
          type="button"
          class="seg-btn"
          :class="{ active: statusFilter === 'disabled' }"
          @click="statusFilter = 'disabled'"
        >
          {{ t("studio.list.filterDisabled", { count: counts.disabled }) }}
        </button>
      </div>
      <div class="templates-toolbar-right">
        <input v-model="query" class="filter-search" type="search" :aria-label="t('studio.list.searchPlaceholder')" :placeholder="t('studio.list.searchPlaceholder')" />
        <select v-if="tags.length" v-model="tag" class="tpl-tag-select" :aria-label="t('ledger.tagFilterAria')">
          <option value="">{{ t("ledger.allTags") }}</option>
          <option v-for="itemTag in tags" :key="itemTag" :value="itemTag">{{ itemTag }}</option>
        </select>
      </div>
    </div>

    <p v-if="error" class="error">{{ error }}</p>
    <p v-if="notice" class="notice-bar">{{ notice }}</p>

    <div v-if="loading && !items.length" class="card-block empty-card">{{ t("studio.list.loading") }}</div>
    <div v-else-if="!filtered.length" class="card-block empty-card">
      <strong>{{ items.length ? t("studio.list.emptyFilteredTitle") : t("studio.list.emptyAllTitle") }}</strong>
      <p class="hint">
        {{
          items.length
            ? t("studio.list.emptyFilteredHint")
            : t("studio.list.emptyAllHint")
        }}
      </p>
    </div>

    <div v-else>
      <div class="bead-legend feature-legend" role="group" :aria-label="t('ledger.featureFilterAria')">
        <span role="button" tabindex="0" class="legend-chip" :class="{ active: featureFilter === 'external' }" :aria-pressed="featureFilter === 'external'" @click="toggleFeature('external')" @keydown.enter.prevent="toggleFeature('external')" @keydown.space.prevent="toggleFeature('external')"><i class="legend-dot external" />{{ t("work.legend.external") }}</span>
        <span role="button" tabindex="0" class="legend-chip" :class="{ active: featureFilter === 'confirm' }" :aria-pressed="featureFilter === 'confirm'" @click="toggleFeature('confirm')" @keydown.enter.prevent="toggleFeature('confirm')" @keydown.space.prevent="toggleFeature('confirm')"><i class="legend-dot confirm" />{{ t("work.legend.confirm") }}</span>
        <span role="button" tabindex="0" class="legend-chip" :class="{ active: featureFilter === 'delivery' }" :aria-pressed="featureFilter === 'delivery'" @click="toggleFeature('delivery')" @keydown.enter.prevent="toggleFeature('delivery')" @keydown.space.prevent="toggleFeature('delivery')"><i class="legend-dot delivery" />{{ t("work.legend.delivery") }}</span>
      </div>
      <div class="lamp-card-grid">
      <article
        v-for="item in filtered"
        :key="item.id"
        class="entity-card"
        :class="{ 'is-disabled': item.status === 'disabled' }"
        @click="openDesign(item.id)"
      >
        <header class="entity-head">
          <div class="entity-title-wrap">
            <h2 class="entity-title" :title="displayTemplateTitle(item.title)">
              {{ displayTemplateTitle(item.title) }}
            </h2>
          </div>

          <div class="entity-head-right" @click.stop>
            <span class="status-chip" :class="'st-' + badgeOf(item).cls">
              <i class="status-dot" />{{ badgeOf(item).text }}
            </span>
            <div class="card-menu-wrap" @keydown.esc="openMenuId = ''">
              <button
                type="button"
                class="btn ghost icon-btn menu-dots"
                :aria-expanded="openMenuId === item.id"
                :aria-label="t('studio.list.moreActionsAria')"
                :disabled="busyId === item.id"
                @click="toggleMenu(item.id, $event)"
              >
                <NavIcon name="more" :size="15" />
              </button>
              <div v-if="openMenuId === item.id" class="card-menu" :class="{ 'open-up': menuAbove }" role="menu">
                <button
                  v-if="item.status === 'published'"
                  type="button"
                  role="menuitem"
                  @click="toggleStatus(item)"
                >
                  {{ t("studio.list.disableTemplate") }}
                </button>
                <button
                  v-else-if="item.status === 'disabled' && item.current_version"
                  type="button"
                  role="menuitem"
                  @click="toggleStatus(item)"
                >
                  {{ t("studio.list.enableTemplate") }}
                </button>
                <button
                  v-if="item.current_version"
                  type="button"
                  role="menuitem"
                  @click="openVersions(item)"
                >
                  {{ t("studio.common.versionsAndFriction") }}
                </button>
                <button v-if="manageImplementations" type="button" role="menuitem" @click="duplicate(item)">{{ t("studio.list.duplicate") }}</button>
                <button v-if="manageImplementations" type="button" role="menuitem" @click="exportPack(item)">{{ t("studio.list.exportDeclaration") }}</button>
                <div v-if="confirmDeleteId === item.id" class="menu-confirm-box" @click.stop>
                  <p>
                    {{
                      (item.order_count || 0) > 0
                        ? t("studio.list.confirmArchiveMsg", { count: item.order_count || 0 })
                        : t("studio.list.confirmDeleteMsg")
                    }}
                  </p>
                  <div class="menu-confirm-actions">
                    <button type="button" class="btn ghost compact" @click="confirmDeleteId = ''">{{ t("studio.common.cancel") }}</button>
                    <button type="button" class="btn danger compact" :disabled="busyId === item.id" @click="remove(item)">
                      {{ (item.order_count || 0) > 0 ? t("studio.list.confirmArchiveBtn") : t("studio.list.confirmDeleteBtn") }}
                    </button>
                  </div>
                </div>
                <button
                  v-else-if="manageImplementations"
                  type="button"
                  role="menuitem"
                  class="danger"
                  @click.stop="confirmDeleteId = item.id"
                >
                  {{ (item.order_count || 0) > 0 ? t("studio.list.archiveMenuBtn") : t("studio.list.deleteMenuBtn") }}
                </button>
              </div>
            </div>
          </div>
        </header>
        <div class="entity-meta">
          <span class="domain-chip">{{ domainText(item.domain) }}</span>
          <span v-for="itemTag in visibleTemplateTags(item.domain, item.tags)" :key="itemTag" class="pill">{{ itemTag }}</span>
          <button v-if="item.kind" type="button" class="link-btn access-link" @click.stop="editingAccess = item">{{ t("studio.list.accessAndTags") }}</button>
        </div>

        <p v-if="item.connector_unverified" class="connector-advisory">{{ t("studio.list.connectorUnverified") }}</p>
        <MiniLampStrip :lamps="item.lamps" :title="structureSummary(item)" />
        <footer class="entity-foot" @click.stop>
          <span class="entity-foot-meta" :title="formatTimeWithZone(item.updated_at)">{{ formatShortTime(item.updated_at) }}</span>
          <div class="card-foot-btns">
            <button v-if="item.current_version" type="button" class="btn compact" @click="openDesign(item.id, item.current_version, true)">{{ t("studio.list.draftNext") }}</button>
            <button type="button" class="btn soft compact" @click="openDesign(item.id)">
              {{ t("studio.list.editTemplate") }}
            </button>
          </div>
        </footer>
      </article>
      </div>
    </div>
  </section>
</template>

<style scoped>
.legend-chip { cursor: pointer; user-select: none; }
.legend-chip.active { font-weight: 600; text-decoration: underline; text-underline-offset: 4px; }
.templates-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}
.templates-toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 0 1 380px;
  min-width: 0;
}
.templates-toolbar-right .filter-search {
  flex: 1 1 180px;
  min-width: 140px;
}
.tpl-tag-select {
  width: auto;
  min-width: 96px;
  max-width: 150px;
  flex: 0 0 auto;
}
.domain-chip {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  border-radius: 4px;
  font-size: 11.5px;
  background: transparent;
  border: 1px solid #d5c9b6;
  color: var(--ink-soft, #3b3630);
  font-weight: 500;
}
.entity-head { align-items: center; }
.entity-meta { margin-top: 0; }
.access-link { margin-left: auto; font-size: 12px; }
.entity-card:has(.card-menu) { z-index: 2; }
.entity-head-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.card-menu-wrap {
  position: relative;
}
.menu-dots {
  width: 28px;
  height: 28px;
  padding: 0;
  font-size: 16px;
  line-height: 1;
}
.card-menu {
  position: absolute;
  top: calc(100% + 4px);
  right: 0;
  z-index: 20;
  min-width: 170px;
  max-height: min(42dvh, 330px);
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 5px;
  border-radius: 11px;
  background: #fff;
  border: 1px solid var(--line);
  box-shadow: 0 12px 32px -8px rgba(24, 21, 17, 0.22);
  display: grid;
  gap: 2px;
}
.card-menu.open-up { top: auto; bottom: calc(100% + 4px); }
.card-menu > button {
  width: 100%;
  text-align: left;
  border: 0;
  background: transparent;
  padding: 7px 10px;
  border-radius: 7px;
  font-size: 13px;
  color: var(--ink);
  cursor: pointer;
  white-space: nowrap;
}
.status-chip, .domain-chip {
  white-space: nowrap;
  flex-shrink: 0;
}
.card-menu button:hover {
  background: var(--paper, #f6f3ed);
}
.card-menu button.danger {
  color: var(--danger);
}
.card-menu button.danger:hover {
  background: #fbeae9;
}
.entity-card.is-disabled {
  opacity: 0.78;
}
.card-foot-btns {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}
.template-filters { flex-wrap: wrap; }
.template-filters input { flex: 0 1 260px; }
.template-structure { font-size: 12.5px; color: var(--muted); margin: 4px 0 8px; font-variant-numeric: tabular-nums; }
.bead-legend {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 14px;
  margin: 0 0 10px;
  font-size: 11.5px;
  color: var(--muted);
}
.bead-legend > span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.legend-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  display: inline-block;
  box-sizing: border-box;
}
.legend-dot.external { background: #2b2621; border: 1.5px solid #2b2621; }
.legend-dot.confirm { background: #fff; border: 1.5px solid #b86c0e; }
.legend-dot.delivery { background: #faf7f2; border: 1.5px solid #d5ba94; }
.lamp-rail-shell { margin-top: auto; }
.entity-foot { margin-top: 0; }
.card-foot-btns { margin-left: auto; justify-content: flex-end; }
.entity-foot-meta { min-width: 0; }
@media (max-width: 640px) {
  .entity-head {
    flex-wrap: wrap;
    row-gap: 8px;
  }
}
</style>
