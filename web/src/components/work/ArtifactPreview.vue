<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import { getToken, request } from "../../api";
import { t } from "../../i18n";
import { type Artifact, type ArtifactTextPage } from "../../workApi";
import MarkdownText from "../MarkdownText.vue";

const props = defineProps<{ root: string; file: Artifact; revision?: number; initiallyOpen?: boolean }>();
const text = ref("");
const kind = ref("");
const image = ref("");
const pdf = ref("");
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

async function loadTextPage(offset = 0) {
  busy.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({ offset: String(offset), limit: "32000" });
    if (props.revision !== undefined) params.set("revision", String(props.revision));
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
      <span class="artifact-icon" aria-hidden="true">📎</span>
      <button type="button" class="artifact-name resource-title" :title="file.filename" @click.stop="preview">{{ file.filename }}</button>
      <span v-if="file.generated_summary" class="tag">{{ t("work.outcome.summary") }}</span>
      <button type="button" class="btn ghost compact" @click.stop="preview">
        {{ visible ? t("work.collapse") : t("work.artifact.preview") }}
      </button>
      <a class="btn ghost compact" :href="downloadHref" :download="file.filename" @click.stop>{{ t("work.artifact.download") }}</a>
    </div>
    <div v-if="visible" class="artifact-body" @click.stop>
      <small v-if="busy && !text && !image && !pdf" class="muted">{{ t("work.artifact.loading") }}</small>
      <img v-else-if="image" :src="image" :alt="file.filename" class="artifact-img" />
      <iframe v-else-if="pdf" :src="pdf" :title="file.filename" class="artifact-pdf" />
      <small v-else-if="binary" class="muted">{{ t("work.artifact.binaryHint") }}</small>
      <template v-else-if="text">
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
</style>
