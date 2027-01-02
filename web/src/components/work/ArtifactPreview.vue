<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import { getToken, request } from "../../api";
import { t } from "../../i18n";
import NavIcon from "../NavIcon.vue";
import { type Artifact, type ArtifactTextPage } from "../../workApi";
import { prepareSheetTable, splitHighlight } from "../../utils/sheetTable";
import SheetNavigation from "../SheetNavigation.vue";
import MarkdownText from "../MarkdownText.vue";

const props = defineProps<{ root: string; file: Artifact; revision?: number; initiallyOpen?: boolean; subBadge?: string }>();
const text = ref("");
const kind = ref("");
const image = ref("");
const pdf = ref("");
const rows = ref<string[][] | null>(null);
const tablePage = ref<ArtifactTextPage>();
const tableTruncated = ref(false);
const formulaCached = ref(false);
const tableSourceMode = ref(false);
const error = ref("");
const visible = ref(false);
const busy = ref(false);
const binary = ref(false);
const nextOffset = ref<number | null>(null);
const htmlMode = ref<"render" | "source">("render");
let controller: AbortController | undefined;

const ext = computed(() => props.file.filename.split(".").pop()?.toLowerCase() || "");
const isImage = computed(() => ["png", "jpg", "jpeg", "gif", "webp"].includes(ext.value) || ["png", "jpeg", "gif", "webp"].includes(kind.value));
const isPdf = computed(() => ext.value === "pdf" || kind.value === "pdf");
const isHtml = computed(() => ["html", "htm"].includes(ext.value) || kind.value === "html");
const isMarkdown = computed(() => ["md", "markdown"].includes(ext.value) || kind.value === "markdown");
const isCsvLike = computed(() => ["csv", "tsv"].includes(ext.value) || kind.value === "csv");
const sheetTable = computed(() => prepareSheetTable(rows.value, tablePage.value?.row_numbers, tablePage.value?.header_row));

const downloadHref = computed(() => {
  const base = props.root + "/artifacts/" + props.file.sha256;
  return props.revision !== undefined ? `${base}?revision=${props.revision}` : base;
});

// Inert template sanitization: strip scripts, iframes, forms, and event handlers; lock with CSP.
const safeHtmlDoc = computed(() => {
  if (!isHtml.value || htmlMode.value !== "render" || !text.value) return "";
  const tpl = document.createElement("template");
  tpl.innerHTML = text.value;
  const allowed = new Set(
    "article section main header footer nav div span p br hr h1 h2 h3 h4 h5 h6 ul ol li dl dt dd table thead tbody tfoot th tr td caption pre code strong em b i blockquote figure figcaption a style".split(
      " ",
    ),
  );
  for (const el of tpl.content.querySelectorAll("*")) {
    if (!allowed.has(el.localName) || el.namespaceURI !== "http://www.w3.org/1999/xhtml") {
      el.remove();
    } else {
      for (const attr of Array.from(el.attributes)) {
        if (!["class", "style", "rowspan", "colspan", "dir", "lang"].includes(attr.name)) {
          el.removeAttribute(attr.name);
        }
      }
    }
  }
  return (
    "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">" +
    tpl.innerHTML
  );
});

function reset() {
  controller?.abort();
  if (image.value) URL.revokeObjectURL(image.value);
  if (pdf.value) URL.revokeObjectURL(pdf.value);
  image.value = "";
  pdf.value = "";
  text.value = "";
  kind.value = "";
  rows.value = null;
  tablePage.value = undefined;
  tableTruncated.value = false;
  formulaCached.value = false;
  tableSourceMode.value = false;
  visible.value = false;
  busy.value = false;
  binary.value = false;
  nextOffset.value = null;
  error.value = "";
}

watch(() => [props.root, props.file.sha256, props.revision, props.initiallyOpen], () => {
  reset();
  if (props.initiallyOpen) void preview();
}, { immediate: true });
onUnmounted(reset);

async function fetchBinaryPreview(mime: string, target: "image" | "pdf") {
  controller = new AbortController();
  const token = getToken();
  const response = await fetch(downloadHref.value, {
    headers: token ? { Authorization: "Bearer " + token } : {},
    signal: controller.signal,
  });
  if (!response.ok) throw Error(t("work.artifact.readFailed"));
  const blob = await response.blob();
  const typed = blob.slice(0, blob.size, mime);
  const url = URL.createObjectURL(typed);
  if (target === "image") image.value = url;
  else pdf.value = url;
}

async function loadTextPage(offset = 0, sheet = 0, column = 0, find = "") {
  busy.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({ offset: String(offset), column: String(column), find, limit: "32000" });
    if (props.revision !== undefined) params.set("revision", String(props.revision));
    if (sheet > 0) params.set("sheet", String(sheet));
    const page = await request<ArtifactTextPage>(
      `${props.root}/artifacts/${props.file.sha256}/text?${params.toString()}`,
    );
    kind.value = page.kind || "";
    if (page.binary) {
      if (["png", "jpeg", "gif", "webp"].includes(page.kind)) {
        await fetchBinaryPreview("image/" + page.kind, "image");
      } else if (page.kind === "pdf") {
        await fetchBinaryPreview("application/pdf", "pdf");
      } else {
        binary.value = true;
      }
      return;
    }
    if (Array.isArray(page.rows)) {
      rows.value = page.rows;
      tablePage.value = page;
      tableTruncated.value = Boolean(page.truncated);
      formulaCached.value = Boolean(page.formula_cached_values);
    } else if (offset === 0) {
      rows.value = null;
      tablePage.value = undefined;
      tableTruncated.value = false;
      formulaCached.value = false;
    }
    text.value = offset > 0 ? text.value + page.text : page.text;
    nextOffset.value = page.next_offset;
  } catch (e) {
    if (!(e instanceof DOMException && e.name === "AbortError")) {
      error.value = e instanceof Error ? e.message : String(e);
    }
  } finally {
    busy.value = false;
  }
}

async function preview() {
  if (visible.value) {
    reset();
    return;
  }
  visible.value = true;
  busy.value = true;
  error.value = "";
  try {
    if (isImage.value) {
      const mime = "image/" + (ext.value === "jpg" ? "jpeg" : ext.value || "png");
      await fetchBinaryPreview(mime, "image");
    } else if (isPdf.value) {
      await fetchBinaryPreview("application/pdf", "pdf");
    } else {
      busy.value = false;
      await loadTextPage(0);
    }
  } catch (e) {
    if (!(e instanceof DOMException && e.name === "AbortError")) {
      error.value = e instanceof Error ? e.message : String(e);
    }
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="artifact-card">
    <div class="artifact-row">
      <NavIcon name="paperclip" :size="14" class="artifact-icon" />
      <button type="button" class="artifact-name resource-title" :title="file.filename" @click.stop="preview">{{ file.filename }}</button>
      <span v-if="subBadge" class="tag">{{ subBadge }}</span>
      <span v-if="file.file_source === 'supplemental'" class="tag">{{ t("work.receipts.supplemental") }}</span>
      <span v-if="file.generated_summary" class="tag">{{ t("work.outcome.summary") }}</span>
      <button type="button" class="btn ghost compact" @click.stop="preview">
        {{ visible ? t("work.collapse") : t("work.artifact.preview") }}
      </button>
      <a class="btn ghost compact" :href="downloadHref" :download="file.filename" @click.stop>{{ t("work.artifact.download") }}</a>
    </div>
    <div v-if="visible" class="artifact-body" @click.stop>
      <small v-if="busy && !text && !image && !pdf && !rows" class="muted">{{ t("work.artifact.loading") }}</small>
      <img v-else-if="image" :src="image" :alt="file.filename" class="artifact-img" />
      <iframe v-else-if="pdf" :src="pdf" :title="file.filename" class="artifact-pdf" />
      <small v-else-if="binary" class="muted">{{ t("work.artifact.binaryHint") }}</small>
      <template v-else-if="rows && (!isCsvLike || !tableSourceMode)">
        <SheetNavigation v-if="tablePage?.sheets?.length" :page="tablePage" :busy="busy" @read="loadTextPage" />
        <div v-if="isCsvLike && text" class="table-bar">
          <button v-if="isCsvLike && text" type="button" class="link-btn" @click="tableSourceMode = true">
            {{ t("work.artifact.source") }}
          </button>
        </div>
        <div class="artifact-table-wrap">
          <table class="artifact-table">
            <thead v-if="sheetTable.headers">
              <tr>
                <th class="row-num-head">{{ t("work.sheet.rowNumHeader") }}</th>
                <th v-for="(h, hIdx) in sheetTable.headers" :key="hIdx" class="col-head">
                  <template v-for="(seg, sIdx) in splitHighlight(h, tablePage?.find)" :key="sIdx">
                    <mark v-if="seg.hit" class="sheet-hit">{{ seg.text }}</mark>
                    <template v-else>{{ seg.text }}</template>
                  </template>
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(r, rIdx) in sheetTable.bodyRows" :key="rIdx">
                <th class="row-num-cell">{{ sheetTable.bodyRowNumbers[rIdx] }}</th>
                <td v-for="(cell, cIdx) in r" :key="cIdx">
                  <template v-for="(seg, sIdx) in splitHighlight(cell, tablePage?.find)" :key="sIdx">
                    <mark v-if="seg.hit" class="sheet-hit">{{ seg.text }}</mark>
                    <template v-else>{{ seg.text }}</template>
                  </template>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <small v-if="tableTruncated" class="muted table-note">{{ t("files.tableTruncated") }}</small>
        <small v-if="formulaCached" class="muted table-note">{{ t("work.artifact.formulaCachedHint") }}</small>
      </template>
      <template v-else-if="text">
        <div v-if="isCsvLike && rows" class="html-switch">
          <button type="button" class="link-btn" @click="tableSourceMode = false">{{ t("work.artifact.tablePreview") }}</button>
        </div>
        <div v-if="isHtml" class="html-switch">
          <button
            type="button"
            class="link-btn"
            :class="{ active: htmlMode === 'render' }"
            @click="htmlMode = 'render'"
          >
            {{ t("work.artifact.safeRender") }}
          </button>
          <button
            type="button"
            class="link-btn"
            :class="{ active: htmlMode === 'source' }"
            @click="htmlMode = 'source'"
          >
            {{ t("work.artifact.source") }}
          </button>
        </div>
        <iframe
          v-if="isHtml && htmlMode === 'render'"
          :title="t('work.artifact.htmlTitle')"
          sandbox=""
          referrerpolicy="no-referrer"
          :srcdoc="safeHtmlDoc"
          class="artifact-html"
        />
        <MarkdownText v-else-if="isMarkdown" :source="text" />
        <pre v-else class="artifact-pre">{{ text }}</pre>
        <div v-if="nextOffset !== null" class="artifact-more">
          <button
            type="button"
            class="btn ghost compact"
            :disabled="busy"
            @click="loadTextPage(nextOffset)"
          >
            {{ busy ? t("work.artifact.loadingMore") : t("work.artifact.loadMore") }}
          </button>
        </div>
      </template>
      <small v-if="error" class="error">{{ error }}</small>
    </div>
  </div>
</template>

<style scoped>
.artifact-card {
  margin-top: 8px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: #fff;
  overflow: hidden;
}
.artifact-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  font-size: 12.5px;
}
.artifact-icon {
  flex-shrink: 0;
}
.artifact-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
  color: var(--ink);
}
.artifact-sha {
  font-size: 11px;
  color: var(--muted);
  background: var(--paper, #f6f3ed);
  padding: 1px 6px;
  border-radius: 6px;
  flex-shrink: 0;
}
.artifact-body {
  padding: 10px 12px;
  border-top: 1px solid #f0ebe2;
  background: var(--surface-soft, #faf7f2);
}
.artifact-img {
  max-width: 100%;
  border-radius: 8px;
  display: block;
}
.artifact-pdf,
.artifact-html {
  width: 100%;
  min-height: 280px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
}
.html-switch {
  display: flex;
  gap: 12px;
  margin-bottom: 8px;
  font-size: 12px;
}
.html-switch .link-btn.active {
  font-weight: 600;
  color: var(--brand, #8a4b12);
  text-decoration: underline;
}
.artifact-pre {
  margin: 0;
  max-height: 280px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font: 12px/1.5 ui-monospace, monospace;
}
.artifact-more {
  margin-top: 8px;
  display: flex;
  justify-content: flex-end;
}
.table-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 8px;
  font-size: 12px;
}
.table-bar select {
  font-size: 12px;
  padding: 3px 8px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: #fff;
}
.artifact-table-wrap {
  max-height: 300px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
}
.artifact-table {
  border-collapse: collapse;
  width: max-content;
  min-width: 100%;
  font-size: 12px;
  white-space: nowrap;
}
.artifact-table th,
.artifact-table td {
  border: 1px solid var(--line);
  padding: 5px 10px;
  min-width: 96px;
  max-width: none;
  overflow-wrap: normal;
  white-space: nowrap;
}
.artifact-table th {
  min-width: 96px;
  color: var(--muted);
  font-weight: 400;
  background: var(--paper, #f6f3ed);
}
.artifact-table thead th {
  position: sticky;
  top: 0;
  color: var(--ink);
  font-weight: 600;
  z-index: 1;
}
.artifact-table .row-num-head {
  min-width: 60px;
  white-space: nowrap;
  color: var(--muted);
  font-weight: 500;
}
.artifact-table .row-num-cell {
  font-variant-numeric: tabular-nums;
}
.sheet-hit {
  background: #fde68a;
  color: inherit;
  padding: 0 2px;
  border-radius: 2px;
}
.table-note {
  display: block;
  margin-top: 6px;
  font-size: 11.5px;
}
</style>
