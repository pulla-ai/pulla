<script setup lang="ts">
import SheetNavigation from "../SheetNavigation.vue";
import { computed, onUnmounted, ref, watch } from 'vue';
import DOMPurify from 'dompurify';
import { fileApi, sizeLabel, type FileEntry, type Preview } from '../../fileApi';
import { prepareSheetTable, splitHighlight } from '../../utils/sheetTable';
import { t } from '../../i18n';
import MarkdownText from '../MarkdownText.vue';

const props = defineProps<{ file: FileEntry }>();
const emit = defineEmits<{ close: []; changed: []; reference: [path: string] }>();
const data = ref<Preview | null>(null), error = ref(''), busy = ref(false), editing = ref(false), draft = ref(''), source = ref(false);
let generation = 0;
const ext = computed(() => props.file.name.split('.').pop()?.toLowerCase() || '');
const url = computed(() => fileApi.url([props.file.path], true) + '&v=' + encodeURIComponent(props.file.etag));
const image = computed(() => ['png','jpg','jpeg','gif','webp','bmp','avif'].includes(ext.value));
const safeHtml = computed(() => '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:; base-uri \'none\'; form-action \'none\'">' + DOMPurify.sanitize(data.value?.text || '', { FORBID_TAGS: ['script','iframe','form','object','embed'], FORBID_ATTR: ['src','href','action'] }));
const sheetTable = computed(() => prepareSheetTable(data.value?.rows, data.value?.row_numbers, data.value?.header_row));
const displayLocation = computed(() => {
  const raw = props.file.path || '';
  const sessionMatch = /^\/pulla\/sessions\/[^/]+\/(.+)$/.exec(raw);
  if (sessionMatch) return `${t('files.sessionFiles')} / ${sessionMatch[1]}`;
  const filesMatch = /^\/pulla\/files\/(.+)$/.exec(raw);
  if (filesMatch) return `${t('files.sharedLibraryName')} / ${filesMatch[1]}`;
  const stripped = raw.replace(/^\/pulla\//, '');
  return stripped || props.file.name;
});

async function load(offset = 0, sheet = 0, column = 0, find = "") {
  const g = ++generation; busy.value = true; error.value = '';
  try {
    const result = await fileApi.preview(props.file.path, { offset, sheet, column, find, limit: 1024 * 1024 });
    if (g !== generation) return;
    if (offset && data.value) result.text = (data.value.text || '') + (result.text || '');
    data.value = result;
  } catch (e) { if (g === generation) error.value = String(e instanceof Error ? e.message : e); }
  finally { if (g === generation) busy.value = false; }
}
async function save() {
  if (!data.value) return;
  busy.value = true; error.value = '';
  try {
    await fileApi.operate('write', { path: props.file.path, text: draft.value, etag: data.value.etag });
    editing.value = false; await load(); emit('changed');
  } catch (e) { error.value = e instanceof Error ? e.message : String(e); }
  finally { busy.value = false; }
}
function canClose() { return !editing.value || draft.value === data.value?.text || confirm(t('files.confirmDiscard')); }
function close() { if (canClose()) emit('close'); }
async function copyPath() { try { await navigator.clipboard.writeText(props.file.path); } catch { error.value = t('files.copyPathFailed'); } }
defineExpose({ canClose });
watch(() => [props.file.path, props.file.etag], () => { data.value = null; editing.value = false; source.value = false; void load(); }, { immediate: true });
onUnmounted(() => generation++);
</script>

<template>
  <section class="fp" :aria-label="t('files.previewAria')">
    <header><div><strong>{{ file.name }}</strong><small>{{ sizeLabel(file.size) }} · {{ file.readonly ? t('files.readonly') : t('files.readwrite') }}</small></div><button class="btn ghost" type="button" @click="close" :aria-label="t('files.closePreviewAria')">×</button></header>
    <div class="fp-actions"><button class="btn" type="button" @click="fileApi.download([file.path])">{{ t('files.download') }}</button><button v-if="data?.editable && !editing" class="btn" type="button" @click="draft = data.text || ''; editing = true">{{ t('files.editText') }}</button><button v-if="editing" class="btn primary" type="button" :disabled="busy" @click="save">{{ t('files.save') }}</button><button v-if="editing" class="btn ghost" type="button" @click="editing = false">{{ t('files.cancel') }}</button><button v-if="['html','htm','md','markdown','csv','tsv'].includes(ext) && !editing" class="btn ghost" type="button" @click="source = !source">{{ source ? t('files.preview') : t('files.source') }}</button></div>
    <p v-if="error" class="error" role="alert">{{ error }}</p><p v-if="busy && !data" class="muted">{{ t('files.loading') }}</p>
    <div class="fp-content">
      <textarea v-if="editing" v-model="draft" :aria-label="t('files.contentAria')" spellcheck="false" />
      <img v-else-if="image" :src="url" :alt="file.name" />
      <iframe v-else-if="ext === 'pdf'" :src="url" :title="file.name" />
      <audio v-else-if="file.mime.startsWith('audio/')" :src="url" controls />
      <video v-else-if="file.mime.startsWith('video/')" :src="url" controls />
      <template v-else-if="data">
        <SheetNavigation v-if="data.sheets?.length" :page="data" :busy="busy" @read="load" />
        <div v-if="data.rows && !source" class="fp-table">
          <table>
            <thead v-if="sheetTable.headers">
              <tr>
                <th class="row-num-head">{{ t('work.sheet.rowNumHeader') }}</th>
                <th v-for="(h, hIdx) in sheetTable.headers" :key="hIdx" class="col-head">
                  <template v-for="(seg, sIdx) in splitHighlight(h, data.find)" :key="sIdx">
                    <mark v-if="seg.hit" class="sheet-hit">{{ seg.text }}</mark>
                    <template v-else>{{ seg.text }}</template>
                  </template>
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, index) in sheetTable.bodyRows" :key="index">
                <th class="row-num-cell">{{ sheetTable.bodyRowNumbers[index] }}</th>
                <td v-for="(cell, col) in row" :key="col">
                  <template v-for="(seg, sIdx) in splitHighlight(cell, data.find)" :key="sIdx">
                    <mark v-if="seg.hit" class="sheet-hit">{{ seg.text }}</mark>
                    <template v-else>{{ seg.text }}</template>
                  </template>
                </td>
              </tr>
            </tbody>
          </table>
          <p v-if="data.truncated" class="muted">{{ t('files.tableTruncated') }}</p>
        </div>
        <iframe v-else-if="['html','htm'].includes(ext) && !source" :srcdoc="safeHtml" sandbox="" referrerpolicy="no-referrer" :title="t('files.htmlPreviewTitle')" />
        <MarkdownText v-else-if="['md','markdown'].includes(ext) && !source" :source="data.text || ''" />
        <pre v-else-if="data.text !== undefined">{{ data.text || t('files.emptyFile') }}</pre>
        <div v-else class="fp-unavailable"><span>{{ t('files.previewUnsupported') }}</span><button class="btn" type="button" @click="fileApi.download([file.path])">{{ t('files.downloadFile') }}</button></div>
        <button v-if="data.next_offset != null && !editing && !data.sheets?.length" class="btn" type="button" :disabled="busy" @click="load(data.next_offset)">{{ t('files.loadMoreContent') }}</button>
      </template>
    </div>
    <footer><span :title="displayLocation">{{ displayLocation }}</span><button class="btn ghost compact" type="button" :title="t('files.copyPath')" @click="copyPath">{{ t('files.copyPath') }}</button></footer>
  </section>
</template>

<style scoped>
.fp{display:flex;flex-direction:column;min-height:0;height:100%;background:var(--surface,#fff);color:var(--ink);overflow:hidden}.fp header{display:flex;gap:12px;align-items:center;justify-content:space-between;padding:16px;border-bottom:1px solid var(--line)}.fp header>div{min-width:0}.fp strong{display:block;overflow-wrap:anywhere}.fp small{display:block;color:var(--muted);font-size:12px;margin-top:4px}.fp-actions{display:flex;flex-wrap:wrap;gap:6px;padding:10px 16px}.fp-content{flex:1;min-height:180px;overflow:auto;padding:16px}.fp-content img,.fp-content video{max-width:100%;max-height:70vh;object-fit:contain}.fp-content audio{max-width:100%}.fp-content iframe{width:100%;height:100%;min-height:420px;border:1px solid var(--line);background:#fff;border-radius:8px}.fp-content pre{white-space:pre-wrap;overflow-wrap:anywhere;font:13px/1.6 ui-monospace,monospace;margin:0}.fp textarea{width:100%;height:100%;min-height:400px;resize:none;font:13px/1.6 ui-monospace,monospace;tab-size:2}.fp-table{overflow:auto}.fp-table table{border-collapse:collapse;white-space:nowrap;font-size:12px;width:max-content;min-width:100%}.fp-table td,.fp-table th{border:1px solid var(--line);padding:7px 10px;min-width:96px;max-width:none;overflow-wrap:normal;white-space:nowrap}.fp-table th{min-width:96px;color:var(--muted);font-weight:400}.fp-table thead th{position:sticky;top:0;background:var(--surface-soft,#f6f3ed);color:var(--ink);font-weight:600;z-index:1}.fp-table .row-num-head{min-width:64px;white-space:nowrap;color:var(--muted);font-weight:500}.fp-table .row-num-cell{font-variant-numeric:tabular-nums;background:var(--surface-soft,#faf7f2)}.sheet-hit{background:#fde68a;color:inherit;padding:0 2px;border-radius:2px}.fp footer{display:flex;align-items:center;padding:8px 16px;border-top:1px solid var(--line);gap:8px;font-size:12px;color:var(--muted)}.fp footer span{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.fp-unavailable{display:grid;gap:12px;justify-content:center;padding:60px 0;color:var(--muted)}.fp .error{padding:0 16px}.fp .btn{font-size:12px;padding:5px 10px}
</style>
