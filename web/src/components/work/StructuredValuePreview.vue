<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { t } from "../../i18n";
import {
  DEFAULT_PAGE_SIZE,
  formatRawExcerpt,
  formatSingleRowJson,
  inspectStructuredValue,
  sliceList,
  sliceObject,
  sliceRecords,
  type RawExcerpt,
} from "../../utils/structuredPreview";

const props = defineProps<{
  value: unknown;
  nested?: boolean;
  submitScope?: boolean;
}>();

const query = ref("");
const page = ref(0);
const rawLoaded = ref<RawExcerpt | null>(null);
const expandedRows = ref<Set<number>>(new Set());

const structured = computed(() => inspectStructuredValue(props.value));

watch(
  () => props.value,
  () => {
    query.value = "";
    page.value = 0;
    rawLoaded.value = null;
    expandedRows.value = new Set();
  },
);
watch(query, () => {
  page.value = 0;
});

function toggleRow(index: number) {
  const next = new Set(expandedRows.value);
  if (next.has(index)) next.delete(index);
  else next.add(index);
  expandedRows.value = next;
}

const recordsPage = computed(() =>
  structured.value.kind === "records"
    ? sliceRecords(structured.value, { query: query.value, page: page.value, pageSize: DEFAULT_PAGE_SIZE })
    : null,
);

const listPage = computed(() =>
  structured.value.kind === "list"
    ? sliceList(structured.value, { query: query.value, page: page.value, pageSize: DEFAULT_PAGE_SIZE })
    : null,
);

const objectPage = computed(() =>
  structured.value.kind === "object"
    ? sliceObject(structured.value, { query: query.value, page: page.value, pageSize: DEFAULT_PAGE_SIZE })
    : null,
);

function onToggleRaw(event: Event) {
  const details = event.target as HTMLDetailsElement | null;
  if (details?.open && !rawLoaded.value) {
    rawLoaded.value = formatRawExcerpt(
      structured.value.kind === "scalar" ? structured.value.text : structured.value.raw,
    );
  }
}
</script>

<template>
  <span v-if="structured.kind === 'scalar'" class="sp-scalar">{{ structured.text }}</span>

  <div v-else-if="structured.kind === 'records' && recordsPage" class="sp-box">
    <div class="sp-bar">
      <span class="sp-badge">{{ t("work.compare.recordsCount", { count: structured.total }) }}</span>
      <span v-if="structured.totalColumns > structured.columns.length" class="sp-meta">
        {{ t("work.compare.columnsShown", { shown: structured.columns.length, total: structured.totalColumns }) }}
      </span>
      <input
        v-if="structured.total > 5"
        v-model="query"
        class="sp-filter"
        type="search"
        :placeholder="t('work.compare.filterPlaceholder')"
        :aria-label="t('work.compare.filterPlaceholder')"
      />
    </div>

    <p v-if="!recordsPage.items.length" class="sp-empty">{{ t("work.compare.filterEmpty") }}</p>
    <div v-else class="sp-table-wrap">
      <table class="sp-table">
        <thead>
          <tr>
            <th class="sp-idx">#</th>
            <th v-for="col in structured.columns" :key="col">{{ col }}</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="row in recordsPage.items" :key="row.index">
            <tr
              class="sp-row-click"
              :class="{ 'is-expanded': expandedRows.has(row.index) }"
              :title="t('work.compare.rowExpandHint')"
              @click="toggleRow(row.index)"
            >
              <td class="sp-idx">
                <span class="sp-caret" aria-hidden="true">{{ expandedRows.has(row.index) ? "▾" : "▸" }}</span>
                <span>{{ row.index }}</span>
                <span
                  v-if="row.extraFieldCount > 0"
                  class="sp-extra-badge"
                  :title="t('work.compare.rowExtraFieldsTitle', { count: row.extraFieldCount })"
                >+{{ row.extraFieldCount }}</span>
              </td>
              <td v-for="(cell, ci) in row.cells" :key="ci" :title="cell">{{ cell }}</td>
            </tr>
            <tr v-if="expandedRows.has(row.index)" class="sp-row-detail">
              <td :colspan="structured.columns.length + 1">
                <pre class="sp-row-json">{{ formatSingleRowJson(row.raw) }}</pre>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>

    <div v-if="recordsPage.totalPages > 1 || query.trim()" class="sp-pager">
      <span class="sp-meta">
        {{ t("work.compare.pageRange", { start: recordsPage.start, end: recordsPage.end, total: recordsPage.filteredTotal }) }}
      </span>
      <span v-if="submitScope && query.trim() && recordsPage.filteredTotal < structured.total" class="sp-filter-scope" role="status">
        {{ t("work.compare.filterScopeNotice", { shown: recordsPage.filteredTotal, total: structured.total }) }}
      </span>
      <div v-if="recordsPage.totalPages > 1" class="sp-pager-btns">
        <button type="button" class="btn ghost compact" :disabled="recordsPage.page <= 0" @click="page = recordsPage.page - 1">
          {{ t("work.compare.prevPage") }}
        </button>
        <span class="sp-meta">{{ recordsPage.page + 1 }} / {{ recordsPage.totalPages }}</span>
        <button type="button" class="btn ghost compact" :disabled="recordsPage.page >= recordsPage.totalPages - 1" @click="page = recordsPage.page + 1">
          {{ t("work.compare.nextPage") }}
        </button>
      </div>
    </div>

    <details class="sp-raw" @toggle="onToggleRaw">
      <summary>{{ t("work.compare.viewRawJson") }}</summary>
      <p v-if="rawLoaded?.truncated" class="sp-meta sp-trunc">
        {{ t("work.compare.rawTruncated", { chars: rawLoaded.shownChars }) }}
      </p>
      <pre v-if="rawLoaded">{{ rawLoaded.text }}</pre>
    </details>
  </div>

  <div v-else-if="structured.kind === 'list' && listPage" class="sp-box">
    <div class="sp-bar">
      <span class="sp-badge">{{ t("work.compare.listCount", { count: structured.total }) }}</span>
      <input
        v-if="structured.total > 10"
        v-model="query"
        class="sp-filter"
        type="search"
        :placeholder="t('work.compare.filterPlaceholder')"
        :aria-label="t('work.compare.filterPlaceholder')"
      />
    </div>
    <p v-if="!listPage.items.length" class="sp-empty">{{ t("work.compare.filterEmpty") }}</p>
    <ol v-else class="sp-list" :start="listPage.start">
      <li v-for="item in listPage.items" :key="item.index">
        <span class="sp-idx-inline">{{ item.index }}.</span> {{ item.text }}
      </li>
    </ol>
    <div v-if="listPage.totalPages > 1 || query.trim()" class="sp-pager">
      <span class="sp-meta">
        {{ t("work.compare.pageRange", { start: listPage.start, end: listPage.end, total: listPage.filteredTotal }) }}
      </span>
      <span v-if="submitScope && query.trim() && listPage.filteredTotal < structured.total" class="sp-filter-scope" role="status">
        {{ t("work.compare.filterScopeNotice", { shown: listPage.filteredTotal, total: structured.total }) }}
      </span>
      <div v-if="listPage.totalPages > 1" class="sp-pager-btns">
        <button type="button" class="btn ghost compact" :disabled="listPage.page <= 0" @click="page = listPage.page - 1">
          {{ t("work.compare.prevPage") }}
        </button>
        <span class="sp-meta">{{ listPage.page + 1 }} / {{ listPage.totalPages }}</span>
        <button type="button" class="btn ghost compact" :disabled="listPage.page >= listPage.totalPages - 1" @click="page = listPage.page + 1">
          {{ t("work.compare.nextPage") }}
        </button>
      </div>
    </div>
    <details class="sp-raw" @toggle="onToggleRaw">
      <summary>{{ t("work.compare.viewRawJson") }}</summary>
      <p v-if="rawLoaded?.truncated" class="sp-meta sp-trunc">
        {{ t("work.compare.rawTruncated", { chars: rawLoaded.shownChars }) }}
      </p>
      <pre v-if="rawLoaded">{{ rawLoaded.text }}</pre>
    </details>
  </div>

  <div v-else-if="structured.kind === 'object' && objectPage" class="sp-box">
    <div class="sp-bar">
      <span class="sp-badge">{{ t("work.compare.objectKeysCount", { count: structured.totalKeys }) }}</span>
      <input
        v-if="structured.totalKeys > 10"
        v-model="query"
        class="sp-filter"
        type="search"
        :placeholder="t('work.compare.filterPlaceholder')"
        :aria-label="t('work.compare.filterPlaceholder')"
      />
    </div>
    <p v-if="!objectPage.items.length" class="sp-empty">{{ t("work.compare.filterEmpty") }}</p>
    <dl v-else class="sp-kv">
      <template v-for="entry in objectPage.items" :key="entry.key">
        <dt>{{ entry.key }}</dt>
        <dd>
          <StructuredValuePreview v-if="entry.isNestedCollection && !nested" :value="entry.raw" nested :submit-scope="submitScope" />
          <template v-else>{{ entry.summary }}</template>
        </dd>
      </template>
    </dl>
    <div v-if="objectPage.totalPages > 1 || query.trim()" class="sp-pager">
      <span class="sp-meta">
        {{ t("work.compare.pageRange", { start: objectPage.start, end: objectPage.end, total: objectPage.filteredTotal }) }}
      </span>
      <span v-if="submitScope && query.trim() && objectPage.filteredTotal < structured.totalKeys" class="sp-filter-scope" role="status">
        {{ t("work.compare.filterScopeNotice", { shown: objectPage.filteredTotal, total: structured.totalKeys }) }}
      </span>
      <div v-if="objectPage.totalPages > 1" class="sp-pager-btns">
        <button type="button" class="btn ghost compact" :disabled="objectPage.page <= 0" @click="page = objectPage.page - 1">
          {{ t("work.compare.prevPage") }}
        </button>
        <span class="sp-meta">{{ objectPage.page + 1 }} / {{ objectPage.totalPages }}</span>
        <button type="button" class="btn ghost compact" :disabled="objectPage.page >= objectPage.totalPages - 1" @click="page = objectPage.page + 1">
          {{ t("work.compare.nextPage") }}
        </button>
      </div>
    </div>
    <details class="sp-raw" @toggle="onToggleRaw">
      <summary>{{ t("work.compare.viewRawJson") }}</summary>
      <p v-if="rawLoaded?.truncated" class="sp-meta sp-trunc">
        {{ t("work.compare.rawTruncated", { chars: rawLoaded.shownChars }) }}
      </p>
      <pre v-if="rawLoaded">{{ rawLoaded.text }}</pre>
    </details>
  </div>

  <div v-else-if="structured.kind === 'long_text'" class="sp-box">
    <div class="sp-bar">
      <span class="sp-badge">{{ t("work.compare.textCharsCount", { count: structured.length }) }}</span>
    </div>
    <div class="sp-excerpt">{{ structured.excerpt }}</div>
    <details class="sp-raw" @toggle="onToggleRaw">
      <summary>{{ t("work.compare.viewRawText") }}</summary>
      <p v-if="rawLoaded?.truncated" class="sp-meta sp-trunc">
        {{ t("work.compare.rawTruncated", { chars: rawLoaded.shownChars }) }}
      </p>
      <pre v-if="rawLoaded">{{ rawLoaded.text }}</pre>
    </details>
  </div>
</template>

<style scoped>
.sp-scalar { overflow-wrap: anywhere; white-space: pre-wrap; }
.sp-box {
  margin-top: 4px;
  border: 1px solid var(--line, #dfd8ca);
  border-radius: 8px;
  background: var(--card, #fff);
  padding: 8px 10px;
  min-width: 0;
}
.sp-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  margin-bottom: 6px;
}
.sp-badge {
  font-size: 11.5px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 4px;
  background: rgba(182, 124, 52, 0.14);
  color: #8c5319;
}
.sp-meta {
  font-size: 11.5px;
  color: var(--muted);
}
.sp-filter-scope {
  font-size: 11.5px;
  font-weight: 600;
  color: #8c5319;
  background: rgba(182, 124, 52, 0.14);
  padding: 2px 7px;
  border-radius: 5px;
}
.sp-filter {
  margin-left: auto;
  min-width: 140px;
  max-width: 240px;
  flex: 1 1 140px;
  padding: 3px 8px;
  font-size: 12px;
  border: 1px solid var(--line, #dfd8ca);
  border-radius: 6px;
  background: var(--paper, #faf7f2);
}
.sp-table-wrap {
  max-width: 100%;
  max-height: 22rem;
  overflow: auto;
  border: 1px solid var(--line, #dfd8ca);
  border-radius: 6px;
}
.sp-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  line-height: 1.45;
}
.sp-table th,
.sp-table td {
  text-align: left;
  padding: 5px 8px;
  border-bottom: 1px solid var(--line, #e8e2d6);
  vertical-align: top;
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sp-table th {
  position: sticky;
  top: 0;
  background: var(--surface-soft, #f6f2ea);
  color: var(--muted);
  font-weight: 600;
  z-index: 1;
}
.sp-idx {
  color: var(--muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  white-space: nowrap;
}
.sp-row-click {
  cursor: pointer;
}
.sp-row-click:hover td {
  background: rgba(182, 124, 52, 0.06);
}
.sp-row-click.is-expanded td {
  background: rgba(182, 124, 52, 0.09);
}
.sp-caret {
  display: inline-block;
  width: 12px;
  color: var(--muted);
}
.sp-extra-badge {
  display: inline-block;
  margin-left: 4px;
  padding: 0 5px;
  border-radius: 4px;
  font-size: 10.5px;
  font-weight: 600;
  background: rgba(182, 124, 52, 0.16);
  color: #8c5319;
}
.sp-row-detail td {
  padding: 6px 8px;
  max-width: none;
  white-space: normal;
  background: var(--surface-soft, #faf7f2);
}
.sp-row-json {
  margin: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 18rem;
  overflow: auto;
  font-size: 11.5px;
  line-height: 1.45;
  padding: 6px 8px;
  border-radius: 6px;
  background: var(--card, #fff);
  border: 1px solid var(--line, #e8e2d6);
}
.sp-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 3px;
  font-size: 12.5px;
}
.sp-idx-inline {
  color: var(--muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  margin-right: 4px;
}
.sp-kv {
  margin: 0;
  display: grid;
  gap: 4px;
  font-size: 12.5px;
}
.sp-kv dt {
  color: var(--muted);
  font-size: 11.5px;
}
.sp-kv dd {
  margin: 0 0 4px;
  overflow-wrap: anywhere;
}
.sp-pager {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: 6px;
}
.sp-pager-btns {
  display: flex;
  align-items: center;
  gap: 6px;
}
.sp-empty {
  margin: 4px 0;
  font-size: 12px;
  color: var(--muted);
}
.sp-excerpt {
  font-size: 12.5px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  color: var(--ink);
}
.sp-raw {
  margin-top: 6px;
  font-size: 12px;
}
.sp-raw summary {
  cursor: pointer;
  color: var(--muted);
}
.sp-raw pre {
  margin: 6px 0 0;
  white-space: pre-wrap;
  max-height: 16rem;
  overflow: auto;
  padding: 8px;
  border-radius: 6px;
  background: var(--surface-soft, #f6f2ea);
}
.sp-trunc {
  margin: 4px 0 0;
}
</style>
