<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRouter, onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router';
import { droppedFiles, relativeName } from '../../droppedFiles';
import { fileApi, joinPath, parentPath, sizeLabel, type FileContext, type FileEntry, type TrashEntry } from '../../fileApi';
import { t, type MessageKey } from '../../i18n';
import { formatShortTime, formatTime, formatTimeWithZone } from '../../api';

const SHORTCUT_KEYS: Record<string, MessageKey> = {
  '/pulla': 'files.shortcutAll',
  '/pulla/files': 'files.shortcutPersonal',
  '/pulla/projects': 'files.shortcutProjects',
  '/pulla/downloads': 'files.shortcutDownloads',
  '/pulla/home': 'files.shortcutHome',
};

function shortcutLabel(s?: { path: string; name: string } | null): string {
  if (!s) return '';
  const key = SHORTCUT_KEYS[s.path];
  return key ? t(key) : s.name;
}
import FilePreview from './FilePreview.vue';
import NavIcon from '../NavIcon.vue';

const props = defineProps<{ sessionId?: string; previewPath?: string; compact?: boolean; initialPath?: string; producingFiles?: string[] }>();
const emit = defineEmits<{ previewed: []; changed: []; close: []; reference: [path: string] }>();
const producingSet = computed(() => new Set((props.producingFiles || []).map(f => f.split('/').pop()!.toLowerCase())));
function isProducingFile(file: FileEntry): boolean {
  return file.kind !== 'dir' && producingSet.value.has((file.name || '').toLowerCase());
}
const router = useRouter();
const context = ref<FileContext | null>(null), path = ref('/pulla'), address = ref(''), addressOpen = ref(false);
const rows = ref<FileEntry[]>([]), selected = ref<string[]>([]), preview = ref<FileEntry | null>(null), previewWide = ref(false);
const view = ref<'files' | 'sessions' | 'trash'>('files'), hidden = ref(false), grid = ref(false), navOpen = ref(false);
const query = ref(''), sessionQuery = ref(''), sort = ref('name'), order = ref('asc'), total = ref(0), nextOffset = ref<number | null>(null), truncated = ref(false), readonly = ref(false);
const busy = ref(false), working = ref(false), error = ref(''), notice = ref(''), trashItems = ref<TrashEntry[]>([]), undo = ref<TrashEntry[]>([]);
const clipboard = ref<{ mode: 'copy' | 'move'; files: FileEntry[] } | null>(null);
const tree = ref<Record<string, FileEntry[]>>({}), expanded = ref<string[]>([]);
const picker = ref<HTMLInputElement | null>(null), folderPicker = ref<HTMLInputElement | null>(null), addressInput = ref<HTMLInputElement | null>(null);
const previewComponent = ref<InstanceType<typeof FilePreview> | null>(null);
const uploading = ref<{ name: string; index: number; count: number; percent: number } | null>(null);
let uploadController: AbortController | undefined, initialization = 0, generation = 0, timer: ReturnType<typeof setInterval> | undefined, searchTimer: ReturnType<typeof setTimeout> | undefined;
const menu = ref<{ x: number; y: number } | null>(null);
const dialog = ref<{ kind: 'name' | 'conflict' | 'confirm'; title: string; value?: string; action?: string; text?: string } | null>(null);
let choice: ((value: string) => void) | undefined;
const filteredSessions = computed(() => context.value?.sessions.filter(s => (s.title + ' ' + (s.work_subject || '') + ' ' + (s.work_id || '') + ' ' + s.id).toLowerCase().includes(sessionQuery.value.toLowerCase())) || []);
const picked = computed(() => rows.value.filter(f => selected.value.includes(f.path)));
const one = computed(() => picked.value.length === 1 ? picked.value[0] : null);
const docker = computed(() => context.value?.mode === 'docker');
const crumbs = computed(() => [{ label: t(docker.value ? 'files.rootContainer' : 'files.localRoot'), path: '/' }, ...path.value.split('/').filter(Boolean).map((part, i, parts) => { const full = '/' + parts.slice(0, i + 1).join('/'); const sc = context.value?.shortcuts.find(s => s.path === full); return { label: (sc ? shortcutLabel(sc) : '') || (part === 'sessions' ? t('files.sessionsFolder') : context.value?.sessions.find(s => s.id === part)?.title || part), path: full }; })]);
const activeSession = computed(() => context.value?.sessions.find(s => path.value === s.path || path.value.startsWith(s.path + '/')));
const isSessionRoot = computed(() => Boolean(activeSession.value && path.value === activeSession.value.path));
const AUX_DIRS = new Set(['scripts', 'inputs', '__pycache__', '.pulla']);
const DELIVERABLE_EXTS = new Set(['xlsx', 'xls', 'csv', 'md', 'pdf', 'docx', 'doc', 'pptx', 'png', 'jpg', 'jpeg', 'webp', 'json']);
function isSharedLink(f: FileEntry): boolean {
  return f.name === 'shared' && Boolean(f.symlink);
}
function isAuxEntry(f: FileEntry): boolean {
  return isSessionRoot.value && f.kind === 'dir' && AUX_DIRS.has(f.name);
}
function entryPriority(f: FileEntry): number {
  if (!isSessionRoot.value) return 1;
  if (isAuxEntry(f)) return 4;
  if (isSharedLink(f)) return 3;
  if (f.kind === 'file') {
    const ext = f.name.split('.').pop()?.toLowerCase() || '';
    if (DELIVERABLE_EXTS.has(ext)) return 0;
    return 1;
  }
  return 2;
}
const displayRows = computed(() => {
  if (!isSessionRoot.value || query.value.trim() || sort.value !== 'name') return rows.value;
  return [...rows.value].sort((a, b) => entryPriority(a) - entryPriority(b));
});
const timeLabel = (value: number) => formatShortTime(new Date(value * 1000).toISOString());
const fullTimeLabel = (value: number) => formatTimeWithZone(new Date(value * 1000).toISOString());
const format = (f: FileEntry) => f.kind === 'dir' ? t('files.kindFolder') : (f.name.includes('.') ? f.name.split('.').pop()?.toUpperCase() : t('files.kindFile')) || t('files.kindFile');
const fileLabel = (f: FileEntry) => {
  if (isSharedLink(f)) return t('files.sharedLibraryName');
  if (f.kind !== 'dir') return f.name;
  const sc = context.value?.shortcuts.find(s => s.path === f.path);
  return context.value?.sessions.find(s => s.path === f.path)?.title || (sc ? shortcutLabel(sc) : '') || (f.path === '/pulla/sessions' ? t('files.sessionsFolder') : f.name);
};
function fail(e: unknown) { error.value = e instanceof Error ? e.message : String(e); }

async function refresh(append = false, quiet = false) {
  const g = ++generation;
  if (!quiet) { busy.value = true; error.value = ''; }
  try {
    if (view.value === 'trash') { const r = await fileApi.trash(); if (g === generation) trashItems.value = r.items; return; }
    if (view.value === 'sessions') return;
    const r = await fileApi.list(path.value, { hidden: hidden.value, query: query.value, sort: sort.value, order: order.value, offset: append ? nextOffset.value || 0 : 0 });
    if (g !== generation) return;
    rows.value = append ? [...rows.value, ...r.files] : r.files;
    total.value = r.total; nextOffset.value = r.next_offset; truncated.value = r.truncated; readonly.value = r.readonly;
    selected.value = selected.value.filter(p => rows.value.some(f => f.path === p));
  } catch (e) { if (g === generation) fail(e); }
  finally { if (g === generation) busy.value = false; }
}
async function initialize() {
  const initial = ++initialization;
  ++generation; context.value = null; preview.value = null; selected.value = []; clipboard.value = null; rows.value = []; query.value = ''; error.value = '';
  try {
    const loaded = await fileApi.context(props.sessionId);
    if (initial !== initialization) return;
    context.value = loaded;
    path.value = props.initialPath || context.value.session_path || context.value.root;
    address.value = path.value; view.value = 'files'; await refresh();
  } catch (e) { if (initial === initialization) fail(e); }
}
function canLeave() { return !previewComponent.value || previewComponent.value.canClose(); }
async function navigate(next: string) {
  if (!canLeave()) return;
  path.value = next || '/'; address.value = path.value; addressOpen.value = false;
  view.value = 'files'; query.value = ''; selected.value = []; preview.value = null; navOpen.value = false; menu.value = null;
  rows.value = []; total.value = 0; nextOffset.value = null;
  await refresh();
}
async function switchView(next: 'files' | 'sessions' | 'trash') {
  if (!canLeave()) return;
  view.value = next; selected.value = []; preview.value = null; query.value = ''; navOpen.value = false; error.value = ''; await refresh();
}
async function expand(directory: string) {
  if (expanded.value.includes(directory)) { expanded.value = expanded.value.filter(p => p !== directory); return; }
  try { tree.value[directory] = (await fileApi.list(directory, { limit: 500 })).files.filter(f => f.kind === 'dir'); expanded.value.push(directory); } catch (e) { fail(e); }
}
function choose(file: FileEntry, event?: MouseEvent) {
  if (event?.metaKey || event?.ctrlKey) { toggle(file.path); return; }
  if (event?.shiftKey && selected.value.length) {
    const start = rows.value.findIndex(f => f.path === selected.value[0]), end = rows.value.indexOf(file);
    selected.value = rows.value.slice(Math.min(start, end), Math.max(start, end) + 1).map(f => f.path); return;
  }
  if (!canLeave()) return;
  selected.value = [file.path]; preview.value = file.kind === 'file' ? file : null;
}
function toggle(p: string) { selected.value = selected.value.includes(p) ? selected.value.filter(v => v !== p) : [...selected.value, p]; }
function all() { selected.value = selected.value.length === rows.value.length ? [] : rows.value.map(f => f.path); }
function contextMenu(file: FileEntry, e: MouseEvent) {
  if (!selected.value.includes(file.path)) selected.value = [file.path];
  menu.value = { x: Math.min(e.clientX, window.innerWidth - 190), y: Math.max(6, Math.min(e.clientY, window.innerHeight - 340)) };
}
function ask(title: string, text: string, kind: 'conflict' | 'confirm' = 'confirm') {
  dialog.value = { kind, title, text };
  return new Promise<string>(resolve => { choice = resolve; });
}
function answer(value = '') { dialog.value = null; choice?.(value); choice = undefined; }
function nameDialog(action: string) { if (!canLeave()) return; menu.value = null; dialog.value = { kind: 'name', title: action === 'rename' ? t('files.rename') : action === 'mkdir' ? t('files.newFolderTitle') : t('files.newTextFileTitle'), action, value: action === 'rename' ? one.value?.name : action === 'write' ? t('files.defaultNewFileName') : '' }; }
async function saveName() {
  const d = dialog.value, name = d?.value?.trim();
  if (!d || !name) return;
  if (name.includes('/') || name === '.' || name === '..') { error.value = t('files.errInvalidName'); return; }
  working.value = true; error.value = '';
  try {
    const result = d.action === 'rename' && one.value ? await fileApi.operate('move', { source: one.value.path, destination: joinPath(parentPath(one.value.path), name) }) : await fileApi.operate(d.action || 'mkdir', { path: joinPath(path.value, name), text: '' });
    dialog.value = null; preview.value = null; await refresh(); selected.value = [result.path]; emit('changed'); notice.value = t('files.saved');
  } catch (e) { fail(e); } finally { working.value = false; }
}
function copy(mode: 'copy' | 'move') { clipboard.value = { mode, files: [...picked.value] }; menu.value = null; notice.value = mode === 'copy' ? t('files.copiedNotice', { n: picked.value.length }) : t('files.cutNotice', { n: picked.value.length }); }
async function paste(destination = path.value, from = clipboard.value) {
  if (!from?.files.length || working.value || !canLeave()) return;
  working.value = true; error.value = ''; let completed = 0;
  try {
    for (const f of from.files) {
      const args = { source: f.path, destination: joinPath(destination, f.name), conflict: '' };
      try { await fileApi.operate(from.mode, args); }
      catch (e) {
        if ((e as { status: number }).status !== 409) throw e;
        const reply = await ask(t('files.conflictTitle'), t('files.conflictKeepBothMsg', { name: f.name }), 'confirm');
        if (reply !== 'yes') continue;
        await fileApi.operate(from.mode, { ...args, conflict: 'keep' });
      }
      completed++;
    }
    if (from.mode === 'move') clipboard.value = null;
    preview.value = null; await refresh(); emit('changed'); notice.value = from.mode === 'move' ? t('files.movedNotice', { n: completed }) : t('files.pastedCopiedNotice', { n: completed });
  } catch (e) { fail(e); notice.value = t('files.partialPasteNotice', { n: completed }); }
  finally { working.value = false; menu.value = null; }
}
async function remove() {
  const targets = picked.value.filter(f => !f.managed);
  if (!targets.length || working.value || !canLeave()) return;
  menu.value = null; working.value = true; error.value = ''; undo.value = [];
  try {
    for (const f of targets) undo.value.push(await fileApi.operate<TrashEntry>('trash', { path: f.path }));
    preview.value = null; await refresh(); emit('changed'); notice.value = t('files.trashedNotice', { n: undo.value.length });
  } catch (e) { fail(e); } finally { working.value = false; }
}
async function restore(item: TrashEntry) {
  working.value = true; error.value = '';
  try {
    try { await fileApi.operate('restore', { id: item.id }); }
    catch (e) { if ((e as { status: number }).status !== 409 || await ask(t('files.restoreConflictTitle'), t('files.restoreConflictMsg')) !== 'yes') throw e; await fileApi.operate('restore', { id: item.id, conflict: 'keep' }); }
    undo.value = undo.value.filter(v => v.id !== item.id); await refresh(); emit('changed'); notice.value = t('files.restoredNotice');
  } catch (e) { fail(e); } finally { working.value = false; }
}
async function undoDelete() { for (const item of [...undo.value]) await restore(item); }
async function purge(item: TrashEntry) {
  if (await ask(t('files.purgeTitle'), t('files.purgeConfirmMsg', { name: item.name })) !== 'yes') return;
  try { await fileApi.operate('purge', { id: item.id }); await refresh(); } catch (e) { fail(e); }
}
async function uploadFiles(list: File[], destination = path.value) {
  if (!list.length || uploading.value) return;
  if (readonly.value) { error.value = t('files.errReadonlyUpload'); return; }
  uploadController = new AbortController(); error.value = ''; let done = 0;
  try {
    for (let index = 0; index < list.length; index++) {
      const file = list[index];
      if (file.size > (context.value?.max_upload || 256 * 1024 * 1024)) throw Error(t('files.errUploadLimit', { name: file.name }));
      const target = joinPath(destination, relativeName(file));
      uploading.value = { name: file.name, index: index + 1, count: list.length, percent: 0 };
      const progress = (percent: number) => { if (uploading.value) uploading.value.percent = percent; };
      try { await fileApi.upload(file, target, '', progress, uploadController.signal); }
      catch (e) {
        if ((e as { status: number }).status !== 409) throw e;
        const reply = await ask(t('files.uploadExistsTitle'), t('files.uploadExistsMsg', { name: file.name }), 'conflict');
        if (!reply || uploadController.signal.aborted) break;
        if (reply === 'skip') continue;
        await fileApi.upload(file, target, reply, progress, uploadController.signal);
      }
      done++;
    }
    notice.value = t('files.uploadedNotice', { n: done }); await refresh(); emit('changed');
  } catch (e) { fail(e); notice.value = t('files.partialUploadNotice', { n: done }); }
  finally { uploading.value = null; uploadController = undefined; }
}
function pickedUpload(e: Event) { const input = e.target as HTMLInputElement; const list = Array.from(input.files || []); input.value = ''; void uploadFiles(list); }
function dragStart(file: FileEntry, e: DragEvent) { const items = selected.value.includes(file.path) ? picked.value : [file]; e.dataTransfer?.setData('application/x-pulla-files', JSON.stringify(items)); if (e.dataTransfer) e.dataTransfer.effectAllowed = 'copyMove'; }
async function drop(e: DragEvent, destination = path.value) {
  const raw = e.dataTransfer?.getData('application/x-pulla-files');
  if (raw) { try { const files = JSON.parse(raw) as FileEntry[]; await paste(destination, { mode: e.altKey ? 'copy' : 'move', files }); } catch (err) { fail(err); } }
  else if (e.dataTransfer) { try { await uploadFiles(await droppedFiles(e.dataTransfer, { includeHidden: true, maxFiles: 4096 }), destination); } catch (err) { fail(err); } }
}
function reference() {
  if (!one.value || !props.sessionId) return;
  emit('reference', one.value.path);
  notice.value = t('files.referencedNotice');
  menu.value = null;
}
function keydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && navOpen.value) { navOpen.value = false; return; }
  if (e.key === 'Escape') { menu.value = null; if (dialog.value) answer(); else if (canLeave()) preview.value = null; return; }
  if (['INPUT','TEXTAREA','SELECT'].includes((e.target as HTMLElement)?.tagName) || dialog.value) return;
  if (e.metaKey || e.ctrlKey) {
    const k = e.key.toLowerCase();
    if (k === 'a') { e.preventDefault(); all(); }
    if (k === 'c' && picked.value.length && !window.getSelection()?.toString()) { e.preventDefault(); copy('copy'); }
    if (k === 'x' && picked.value.length) { e.preventDefault(); copy('move'); }
    if (k === 'v' && clipboard.value) { e.preventDefault(); void paste(); }
  } else if (e.key === 'Delete' && picked.value.length) { e.preventDefault(); void remove(); }
}
function download() { fileApi.download(selected.value); menu.value = null; }
function copyPath() { if (one.value) void navigator.clipboard.writeText(one.value.path); menu.value = null; }
function startAddress() { address.value = path.value; addressOpen.value = true; nextTick(() => addressInput.value?.select()); }
onBeforeRouteLeave(() => canLeave());
onBeforeRouteUpdate(() => canLeave());
function modalKey(e: KeyboardEvent) {
  if (!dialog.value && !(preview.value && (props.compact || previewWide.value))) return;
  if (e.key === 'Escape') { e.preventDefault(); if (dialog.value) answer(); else if (canLeave()) { preview.value = null; previewWide.value = false; } }
  if (e.key === 'Tab') {
    const overlays = document.querySelectorAll('.fm-modal-overlay');
    const elements = Array.from(overlays[overlays.length - 1]?.querySelectorAll<HTMLElement>('button:not(:disabled), input, textarea, select, [tabindex="0"]') || []);
    const first = elements[0], last = elements.at(-1);
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus(); }
  }
}
watch(dialog, async value => { if (value) { await nextTick(); const input = document.querySelector<HTMLInputElement>('.fm-dialog input'); if (input) { input.focus(); input.select(); } else document.querySelector<HTMLButtonElement>('.fm-dialog button')?.focus(); } });
watch(() => [props.sessionId, props.initialPath], initialize, { immediate: true });
watch(() => [context.value?.session_path, props.previewPath], async ([base, rel], _, cleanup) => {
  if (!base || !rel) return;
  let stale = false;
  cleanup(() => { stale = true; });
  try {
    const target = joinPath(base, rel);
    const file = rows.value.find(f => f.path === target) ||
      (await fileApi.list(parentPath(target), { query: rel.split('/').pop()! })).files.find(f => f.path === target);
    if (stale) return;
    if (file?.kind === 'file') choose(file);
    else error.value = t('chat.fileMoved');
  } catch (e) { if (!stale) fail(e); }
  finally { if (!stale) emit('previewed'); }
});
watch([hidden, sort, order], () => void refresh());
watch(query, () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => void refresh(), 250); });
onMounted(() => { window.addEventListener('keydown', modalKey); timer = setInterval(() => { if (!document.hidden && !working.value && !uploading.value && !busy.value && view.value === 'files' && nextOffset.value == null) void refresh(false, true); }, 6000); });
onUnmounted(() => { window.removeEventListener('keydown', modalKey); initialization++; generation++; clearInterval(timer); clearTimeout(searchTimer); uploadController?.abort(); choice?.(''); });
defineExpose({ refresh, canLeave });
</script>

<template>
  <section class="fm" :class="{ compact, 'nav-open': navOpen }" :aria-label="t('files.managerAria')" tabindex="0" @keydown="keydown" @dragover.stop.prevent @drop.stop.prevent="drop($event)" @click="menu = null">
    <header class="fm-heading">
      <div class="fm-title"><strong>{{ compact ? t('files.compactTitle') : t('files.myFilesTitle') }}</strong></div>
      <div v-if="compact" class="fm-heading-actions"><button class="btn ghost" type="button" @click="canLeave() && router.push({ path: '/me/files', query: { path, session: sessionId } })">{{ t('files.expand') }}</button><button class="btn ghost" type="button" @click="emit('close')">{{ t('files.collapse') }}</button></div>
      <input v-if="view === 'files'" class="filter-search fm-search" v-model="query" type="search" :placeholder="t('files.searchPlaceholder')" :aria-label="t('files.searchAria')" />
    </header>
    <div class="fm-layout">
      <button v-if="navOpen" type="button" class="fm-nav-backdrop" :aria-label="t('files.collapse')" @click="navOpen = false" />
      <nav class="fm-sidebar" :aria-label="t('files.locationsAria')">
        <button v-if="context?.session_path" class="fm-location" :class="{ active: path === context.session_path && view === 'files' }" type="button" @click="navigate(context.session_path)"><NavIcon name="circle-dot" :size="14" /> {{ t('files.currentSession') }}</button>
        <div v-for="shortcut in context?.shortcuts || []" :key="shortcut.path" class="fm-tree-group"><div class="fm-tree-row"><button class="fm-expander" type="button" :aria-label="expanded.includes(shortcut.path) ? t('files.collapseFolderAria', { name: shortcutLabel(shortcut) }) : t('files.expandFolderAria', { name: shortcutLabel(shortcut) })" @click="expand(shortcut.path)">{{ expanded.includes(shortcut.path) ? '▾' : '▸' }}</button><button class="fm-location" :class="{ active: path === shortcut.path && view === 'files' }" type="button" @click="navigate(shortcut.path)">{{ shortcutLabel(shortcut) }}</button></div><div v-if="expanded.includes(shortcut.path)" class="fm-tree-children"><button v-for="dir in tree[shortcut.path]" :key="dir.path" type="button" @click="navigate(dir.path)" :title="dir.path"><NavIcon name="folder" :size="13" /> <span>{{ fileLabel(dir) }}</span></button><small v-if="!tree[shortcut.path]?.length" class="muted">{{ t('files.noSubfolders') }}</small></div></div>
        <div class="fm-sidebar-divider" /><button class="fm-location" :class="{ active: view === 'sessions' }" type="button" @click="switchView('sessions')"><NavIcon name="layers" :size="14" /> {{ t('files.bySession') }}</button><button class="fm-location" :class="{ active: view === 'trash' }" type="button" @click="switchView('trash')"><NavIcon name="trash" :size="14" /> {{ t('files.trash') }}</button><div class="fm-sidebar-foot">{{ t(docker ? 'files.sidebarFootLine1' : 'files.localFoot') }}<br>{{ t('files.sidebarFootLine2') }}</div>
      </nav>
      <main class="fm-main">
        <div class="fm-navigation"><button class="btn ghost fm-nav-toggle" type="button" :aria-expanded="navOpen" @click="navOpen = !navOpen">{{ t('files.navLocations') }}</button><template v-if="view === 'files'"><button class="btn ghost icon-btn" type="button" :aria-label="t('files.upAria')" :disabled="path === '/' || busy" @click="navigate(parentPath(path))"><NavIcon name="arrow-up" :size="14" /></button><button class="btn ghost icon-btn" type="button" :aria-label="t('files.refreshAria')" :disabled="busy" @click="refresh()"><NavIcon name="refresh" :size="14" /></button><form v-if="addressOpen" class="fm-address" @submit.prevent="navigate(address)"><input ref="addressInput" v-model="address" :aria-label="t(docker ? 'files.pathInputAria' : 'files.localPath')" :placeholder="docker ? '/pulla' : '/'" @keydown.esc.stop="addressOpen = false" /></form><div v-else class="fm-breadcrumb"><template v-for="(crumb, i) in crumbs" :key="crumb.path"><span v-if="i" aria-hidden="true">/</span><button type="button" :title="crumb.path" @click="navigate(crumb.path)">{{ crumb.label }}</button></template></div><button v-if="!addressOpen" class="fm-path-button" type="button" @click="startAddress" :aria-label="t('files.enterPathAria')">{{ t('files.pathBtn') }}</button></template><strong v-else>{{ view === 'sessions' ? t('files.bySession') : t('files.trash') }}</strong></div>
        <div v-if="view === 'files'" class="fm-toolbar">
          <div class="fm-tools">
            <button class="btn" type="button" :disabled="readonly || busy || !!uploading" @click="picker?.click()">{{ t('files.uploadBtn') }}</button>
            <button class="btn" type="button" :disabled="readonly || busy || !!uploading" @click="folderPicker?.click()">{{ t('files.uploadFolderBtn') }}</button>
            <button class="btn" type="button" :disabled="readonly || busy" @click="nameDialog('mkdir')">{{ t('files.newFolderBtn') }}</button>
            <button class="btn" type="button" :disabled="readonly || busy" @click="nameDialog('write')">{{ t('files.newFileBtn') }}</button>
            <button v-if="clipboard" class="btn" type="button" :disabled="readonly || working" @click="paste()">{{ t('files.pasteBtn', { n: clipboard.files.length }) }}</button>
          </div>
          <div class="fm-options">
            <label><input v-model="hidden" type="checkbox" /> {{ t('files.showHidden') }}</label>
            <select v-model="sort" :aria-label="t('files.sortAria')"><option value="name">{{ t('files.sortName') }}</option><option value="modified">{{ t('files.sortModified') }}</option><option value="size">{{ t('files.sortSize') }}</option></select>
            <button class="fm-small" type="button" @click="order = order === 'asc' ? 'desc' : 'asc'" :aria-label="order === 'asc' ? t('files.sortDescAria') : t('files.sortAscAria')">{{ order === 'asc' ? '↑' : '↓' }}</button>
            <button class="fm-small" type="button" @click="grid = !grid">{{ grid ? t('files.viewList') : t('files.viewGrid') }}</button>
            <button v-if="context?.session_path && path !== context.session_path" class="fm-small fm-return" type="button" @click="navigate(context.session_path)">{{ t('files.returnSession') }}</button>
            <span v-if="readonly" class="muted">{{ t('files.readonlyHere') }}</span>
          </div>
        </div>
        <div v-if="selected.length && view === 'files'" class="fm-selection"><span>{{ t('files.selectedCount', { n: selected.length }) }}</span><button class="fm-small" type="button" @click="copy('copy')">{{ t('files.copy') }}</button><button class="fm-small" type="button" :disabled="picked.some(f => f.managed)" @click="copy('move')">{{ t('files.cut') }}</button><button class="fm-small" type="button" @click="download">{{ t('files.download') }}</button><button v-if="one && !one.managed" class="fm-small" type="button" @click="nameDialog('rename')">{{ t('files.rename') }}</button><button class="fm-small" type="button" :disabled="working || picked.some(f => f.managed)" @click="remove">{{ t('files.delete') }}</button><button v-if="compact && sessionId && one" class="fm-small" type="button" @click="reference">{{ t('files.referenceToChat') }}</button><button class="fm-small" type="button" @click="selected = []">{{ t('files.clearSelection') }}</button></div>
        <p v-if="error" class="fm-error" role="alert">{{ error }} <button class="fm-small" type="button" @click="refresh()">{{ t('files.retry') }}</button></p>
        <div v-if="uploading" class="fm-upload" role="status"><span>{{ uploading.index }}/{{ uploading.count }} · {{ uploading.name }}</span><progress :value="uploading.percent" max="100" /><span>{{ uploading.percent }}%</span><button class="fm-small" type="button" @click="uploadController?.abort(); answer()">{{ t('files.cancel') }}</button></div>
        <div class="fm-content">
          <div v-if="view === 'files'" class="fm-file-area">
            <div v-if="busy && !rows.length" class="fm-empty">{{ t(docker ? 'files.openingFiles' : 'files.localOpening') }}</div>
            <div v-else-if="!rows.length && !error" class="fm-empty"><strong>{{ query ? t('files.emptySearchTitle') : t('files.emptyFolderTitle') }}</strong><span>{{ query ? t('files.emptySearchHint') : t('files.emptyFolderHint') }}</span></div>
            <div v-else :class="grid ? 'fm-grid' : 'fm-list'" role="list" :aria-label="t('files.fileListAria')">
              <div v-if="!grid" class="fm-list-head"><input type="checkbox" :checked="!!rows.length && selected.length === rows.length" :aria-label="t('files.selectAllAria')" @change="all" /><span>{{ t('files.sortName') }}</span><span>{{ t('files.sortModified') }}</span><span>{{ t('files.sortSize') }}</span><span /></div>
              <div v-for="file in displayRows" :key="file.path" class="fm-file" :class="{ selected: selected.includes(file.path), cut: clipboard?.mode === 'move' && clipboard.files.some(f => f.path === file.path), aux: isAuxEntry(file) }" role="listitem" draggable="true" @dragstart="dragStart(file, $event)" @dragover.stop.prevent @drop.stop.prevent="drop($event, file.kind === 'dir' ? file.path : path)" @click="choose(file, $event)" @dblclick="file.kind === 'dir' ? navigate(file.symlink && file.target ? file.target : file.path) : (previewWide = true)" @contextmenu.prevent.stop="contextMenu(file, $event)">
                <input type="checkbox" :checked="selected.includes(file.path)" :aria-label="t('files.selectFileAria', { name: fileLabel(file) })" @click.stop @change="toggle(file.path)" />
                <button class="fm-file-name" type="button" :title="fileLabel(file)" @click.stop="file.kind === 'dir' ? navigate(file.symlink && file.target ? file.target : file.path) : choose(file, $event)"><span class="fm-icon" :class="{ folder: file.kind === 'dir' }"><img v-if="grid && file.mime.startsWith('image/') && file.size < 10000000 && !file.name.endsWith('.svg')" :src="fileApi.url([file.path], true)" loading="lazy" alt="" /><template v-else-if="file.kind !== 'dir'">{{ format(file).slice(0, 5) }}</template></span><span><strong>{{ fileLabel(file) }}<span v-if="isProducingFile(file)" class="fm-producing-tag">{{ t('chat.progress.producingTag') }}</span><span v-if="isAuxEntry(file)" class="fm-aux-tag">{{ t('files.auxiliaryGroup') }}</span></strong><small v-if="compact && file.kind !== 'dir'" class="fm-compact-meta" :title="fullTimeLabel(file.modified)">{{ timeLabel(file.modified) }} · {{ sizeLabel(file.size) }}</small><small v-if="query || (activeSession && file.kind === 'dir' && fileLabel(file) !== file.name && !isSharedLink(file))">{{ query ? parentPath(file.path) : file.name }}</small><small v-if="file.symlink && !isSharedLink(file)">{{ t('files.symlink') }}</small></span></button>
                <span class="fm-date" :title="fullTimeLabel(file.modified)">{{ timeLabel(file.modified) }}</span><span class="fm-size">{{ file.kind === 'dir' ? '—' : sizeLabel(file.size) }}</span><button class="fm-more" type="button" :aria-label="t('files.moreActionsAria', { name: file.name })" @click.stop="contextMenu(file, $event)"><NavIcon name="more" :size="15" /></button>
              </div>
            </div>
            <button v-if="nextOffset != null" class="btn fm-load-more" type="button" :disabled="busy" @click="refresh(true)">{{ t('files.loadMore') }}</button><p v-if="truncated" class="muted">{{ t('files.truncatedHint') }}</p>
          </div>
          <div v-else-if="view === 'sessions'" class="fm-session-list"><input v-model="sessionQuery" type="search" :placeholder="t('files.searchSessionsPlaceholder')" :aria-label="t('files.searchSessionsAria')" /><div v-if="!filteredSessions.length" class="fm-empty">{{ t('files.noMatchingSessions') }}</div><button v-for="session in filteredSessions" :key="session.id" class="fm-session" type="button" @click="navigate(session.path)"><span class="fm-icon folder" aria-hidden="true"></span><span><strong class="fm-session-title">{{ session.work_subject || session.title || t('files.untitledSession') }}<span v-if="session.work_status" class="fm-work-badge" :class="session.work_status === 'goal_met' ? 'archived' : 'active'">{{ session.work_status === 'goal_met' ? t('files.workStatusArchived') : t('files.workStatusActive') }}</span></strong><small :title="formatTimeWithZone(session.updated_at)">{{ formatTime(session.updated_at) }}<template v-if="session.work_id"> · {{ session.work_id.slice(0, 8) }}</template><template v-if="session.builder_id"> · {{ t('files.templateBuilderTag') }}</template></small></span><span>{{ t('files.enterFolder') }}</span></button></div>
          <div v-else class="fm-trash"><div v-if="!trashItems.length" class="fm-empty">{{ t('files.trashEmpty') }}</div><div v-for="item in trashItems" :key="item.id" class="fm-trash-row"><div><strong>{{ item.name }}</strong><small>{{ item.path }}</small><small>{{ timeLabel(item.deleted_at) }}</small></div><button class="btn" type="button" :disabled="working" @click="restore(item)">{{ t('files.restore') }}</button><button class="btn ghost" type="button" :disabled="working" @click="purge(item)">{{ t('files.purgeTitle') }}</button></div></div>
          <aside v-if="preview && !compact && !previewWide" class="fm-preview"><div class="fm-preview-top"><button class="fm-small" type="button" @click="canLeave() && (previewWide = true)">{{ t('files.expandPreview') }}</button></div><FilePreview ref="previewComponent" :file="preview" @close="preview = null" @changed="refresh(); emit('changed')" /></aside>
        </div>
        <footer class="fm-status"><span>{{ notice || (view === 'files' ? t('files.statusItems', { n: total }) : view === 'sessions' ? t('files.statusSessions', { n: filteredSessions.length }) : t('files.statusTrash', { n: trashItems.length })) }}</span><button v-if="undo.length" class="fm-small" type="button" :disabled="working" @click="undoDelete">{{ t('files.undoDelete') }}</button><button v-if="notice" class="fm-small fm-notice-close" type="button" @click="notice = ''"><NavIcon name="close" :size="13" /></button></footer>
      </main>
    </div>
    <input ref="picker" type="file" multiple hidden @change="pickedUpload" /><input ref="folderPicker" type="file" multiple webkitdirectory hidden @change="pickedUpload" />
    <div v-if="menu" class="fm-menu" :style="{ left: menu.x + 'px', top: menu.y + 'px' }" @click.stop><button v-if="one?.kind === 'dir'" type="button" @click="navigate(one.path)">{{ t('files.openFolder') }}</button><button type="button" @click="copy('copy')">{{ t('files.copy') }}</button><button type="button" :disabled="picked.some(f => f.managed)" @click="copy('move')">{{ t('files.cut') }}</button><button v-if="one" type="button" :disabled="one.managed" @click="nameDialog('rename')">{{ t('files.rename') }}</button><button type="button" @click="download">{{ one?.kind === 'dir' || picked.length > 1 ? t('files.downloadZip') : t('files.download') }}</button><button v-if="one" type="button" @click="copyPath">{{ t('files.copyPath') }}</button><button v-if="compact && one && sessionId" type="button" @click="reference">{{ t('files.referenceToCurrentChat') }}</button><button type="button" :disabled="picked.some(f => f.managed)" @click="remove">{{ t('files.moveToTrash') }}</button></div>
    <Teleport to="body"><div v-if="preview && (compact || previewWide)" class="fm-modal-overlay" @click.self="canLeave() && (preview = null)"><section class="fm-preview-modal" role="dialog" aria-modal="true" :aria-label="preview.name"><FilePreview ref="previewComponent" :file="preview" @close="preview = null; previewWide = false" @changed="refresh(); emit('changed')" /></section></div><div v-if="dialog" class="fm-modal-overlay" @click.self="answer()"><section class="fm-dialog" role="dialog" aria-modal="true" :aria-label="dialog.title"><header><strong>{{ dialog.title }}</strong><button class="btn ghost icon-btn" type="button" :aria-label="t('files.closeDialogAria')" @click="answer()"><NavIcon name="close" :size="15" /></button></header><p v-if="dialog.text">{{ dialog.text }}</p><form v-if="dialog.kind === 'name'" @submit.prevent="saveName"><label>{{ t('files.nameLabel') }}<input v-model="dialog.value" :aria-label="t('files.nameLabel')" autofocus /></label><p v-if="error" class="error">{{ error }}</p><footer><button class="btn" type="button" @click="answer()">{{ t('files.cancel') }}</button><button class="btn primary" :disabled="working || !dialog.value?.trim()">{{ t('files.save') }}</button></footer></form><footer v-else-if="dialog.kind === 'conflict'"><button class="btn" type="button" @click="answer('skip')">{{ t('files.skip') }}</button><button class="btn" type="button" @click="answer('replace')">{{ t('files.replace') }}</button><button class="btn primary" type="button" @click="answer('keep')">{{ t('files.keepBoth') }}</button></footer><footer v-else><button class="btn" type="button" @click="answer()">{{ t('files.cancel') }}</button><button class="btn primary" type="button" @click="answer('yes')">{{ t('files.confirm') }}</button></footer></section></div></Teleport>
  </section>
</template>

<style scoped>
.fm{container:files / inline-size;position:relative;height:100%;min-height:0;display:flex;flex-direction:column;background:var(--surface,#fff);color:var(--ink);border:1px solid var(--line);border-radius:12px;overflow:hidden;outline-offset:2px}
.fm-heading{display:flex;align-items:center;justify-content:space-between;padding:18px 22px;border-bottom:1px solid var(--line);gap:10px}
.fm-title{display:flex;align-items:baseline;gap:12px}
.fm-heading strong{font-size:20px;white-space:nowrap}
.fm-heading small{display:block;color:var(--muted);font-size:12px;margin-top:4px}
.fm-heading-actions{display:flex;gap:6px}
.fm-heading .fm-search{flex:0 1 280px}
.compact .fm-heading{flex-wrap:wrap}
.compact .fm-heading .fm-search{flex:1 0 100%}
.fm-layout{display:flex;position:relative;flex:1;min-height:0}
.fm-sidebar{width:192px;flex-shrink:0;padding:16px 10px;background:var(--surface-soft,#f8f6f0);border-right:1px solid var(--line);overflow:auto;display:flex;flex-direction:column;gap:4px}
.fm-location{display:flex;align-items:center;gap:10px;background:transparent;border:0;text-align:left;border-radius:7px;padding:9px 10px;min-width:0;font-size:13px;color:inherit;cursor:pointer}
.fm-location.active{background:var(--paper,#eee8dd);font-weight:600}
.fm-location:hover,.fm-tree-children button:hover{background:var(--line)}
.fm-tree-row{display:flex}
.fm-tree-row .fm-location{flex:1;padding-left:3px}
.fm-expander{border:0;background:transparent;color:var(--muted);width:25px;cursor:pointer}
.fm-tree-children{padding:0 4px 6px 30px;display:grid;gap:2px}
.fm-tree-children button{display:flex;align-items:center;gap:6px;border:0;background:transparent;text-align:left;overflow:hidden;padding:6px 4px;border-radius:5px;color:var(--muted);font-size:12px;cursor:pointer}
.fm-tree-children button span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.fm-sidebar-divider{border-top:1px solid var(--line);margin:10px}
.fm-sidebar-foot{margin-top:auto;padding:24px 10px 4px;color:var(--muted);font-size:11px;line-height:1.7}
.fm-main{display:flex;flex-direction:column;flex:1;min-width:0;min-height:0}
.fm-navigation{display:flex;align-items:center;gap:6px;padding:10px 16px;border-bottom:1px solid var(--line);min-height:50px}
.fm-breadcrumb{display:flex;align-items:center;gap:5px;min-width:0;flex:1;flex-wrap:wrap;font-size:12px;color:var(--muted)}
.fm-breadcrumb button{border:0;background:transparent;padding:4px;color:inherit;max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer}
.fm-breadcrumb button:last-of-type{color:var(--ink)}
.fm-path-button{margin-left:auto}
.fm-address{flex:1;min-width:0}
.fm-address input{width:100%;font:13px ui-monospace,monospace;padding:7px}
.fm-toolbar{display:flex;align-items:center;justify-content:space-between;gap:8px 16px;flex-wrap:wrap;padding:12px 16px 8px}
.fm-tools{display:flex;flex-wrap:wrap;gap:6px}
.fm .btn{font-size:12px;padding:6px 10px}
.fm-options{display:flex;align-items:center;gap:8px;flex-wrap:wrap;color:var(--muted);font-size:12px}
.fm-options label{display:flex;align-items:center;gap:5px;margin:0}
.fm-options input[type=checkbox],.fm-file input,.fm-list-head input{width:14px;height:14px;accent-color:var(--ink);flex-shrink:0}
.fm-options select{max-width:150px;height:28px;padding:0 24px 0 8px;font-size:12px}
.fm-small{font:inherit;font-size:12px;height:28px;display:inline-flex;align-items:center;justify-content:center;border:1px solid transparent;border-radius:6px;padding:0 8px;background:transparent;color:inherit;cursor:pointer}
.fm-options .fm-small{border-color:var(--line);background:#fff}
.fm-options .fm-small:hover{background:var(--surface-soft,#f5f2ec)}
.fm-small:hover{background:var(--surface-soft,#f5f2ec)}
.fm-small:disabled{opacity:.4;cursor:default}
.fm-return{margin-left:auto}
.fm-selection{display:flex;align-items:center;flex-wrap:wrap;gap:6px;font-size:12px;padding:8px 16px;border-block:1px solid var(--line);background:var(--surface-soft,#f8f5ee)}
.fm-content{display:flex;flex:1;min-height:0;overflow:hidden}
.fm-file-area{flex:1;min-width:0;overflow:auto;padding:0 12px 12px}
.fm-list-head,.fm-list .fm-file{display:grid;grid-template-columns:22px minmax(0,1fr) 172px 76px 28px;align-items:center;gap:8px;padding:8px}
.fm-list-head{position:sticky;top:0;background:var(--surface,#fff);font-size:11px;color:var(--muted);z-index:1;border-bottom:1px solid var(--line)}
.fm-file{border-radius:7px;user-select:none}
.fm-file:hover{background:var(--surface-soft,#f7f4ed)}
.fm-file.selected{background:var(--paper,#eee7db)}
.fm-file.cut{opacity:.55}
.fm-file.aux{opacity:.72}
.fm-aux-tag{margin-left:6px;font-size:10.5px;font-weight:500;padding:1px 5px;border-radius:4px;background:var(--surface-soft,#f2ede3);color:var(--muted)}
.fm-session-title{display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap}
.fm-work-badge{font-size:11px;font-weight:500;padding:1px 6px;border-radius:4px;white-space:nowrap}
.fm-work-badge.active{background:#fbf1df;color:#8a4b12}
.fm-work-badge.archived{background:#e6f3eb;color:#207448}
.fm-file-name{display:flex;align-items:center;gap:10px;min-width:0;border:0;background:transparent;text-align:left;color:inherit;padding:4px 0;cursor:pointer}
.fm-file-name>span:last-child{min-width:0;flex:1}
.fm-file-name strong{display:block;font-size:13px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.fm-file-name small{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px;color:var(--muted);margin-top:3px}
.fm-icon{display:grid;place-items:center;flex-shrink:0;width:30px;height:34px;border-radius:5px;border:1px solid var(--line);background:var(--surface,#fff);font-size:9px;color:var(--muted);overflow:hidden}
.fm-icon.folder{border:0;background:none}
.fm-icon.folder::before{
  content:"";width:82%;aspect-ratio:1.2;
  background:center / contain no-repeat url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 20'%3E%3Cpath fill='%23ae7439' d='M1 4a2 2 0 0 1 2-2h6l2.5 2.5H21a2 2 0 0 1 2 2V16H1z'/%3E%3Crect x='1' y='6' width='22' height='13' rx='2' fill='%23d4a063'/%3E%3C/svg%3E");
}
.fm-icon img{height:100%;width:100%;object-fit:cover}
.fm-date,.fm-size{font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums}
.fm-compact-meta{display:block;font-size:11px;color:var(--muted);font-variant-numeric:tabular-nums}
.fm-producing-tag{display:inline-block;margin-left:5px;padding:0 5px;border-radius:4px;font-size:10.5px;font-weight:600;color:#8c5319;background:rgba(182,124,52,0.16)}
.fm-more{display:inline-flex;align-items:center;justify-content:center;width:28px;height:28px;padding:0;border:0;border-radius:6px;background:transparent;color:var(--muted);cursor:pointer}
.fm-more:hover{background:var(--line);color:var(--ink)}
.fm-notice-close{display:inline-flex;align-items:center;justify-content:center}
.fm-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(125px,1fr));gap:8px;padding-top:8px}
.fm-grid .fm-file{padding:10px;position:relative;text-align:center}
.fm-grid .fm-file>input{position:absolute;top:8px;left:8px}
.fm-grid .fm-file-name{display:flex;flex-direction:column;gap:8px;width:100%;text-align:center;padding:12px 0 4px}
.fm-grid .fm-icon{width:64px;height:64px;font-size:12px}
.fm-grid .fm-file-name>span:last-child{width:100%}
.fm-grid .fm-date{display:none}
.fm-grid .fm-more{position:absolute;right:6px;top:3px}
.fm-empty{display:flex;align-items:center;justify-content:center;flex-direction:column;gap:10px;padding:75px 16px;color:var(--muted);font-size:13px;text-align:center}
.fm-empty strong{font-size:15px;font-weight:500;color:var(--ink)}
.fm-preview{width:43%;min-width:280px;display:flex;flex-direction:column;border-left:1px solid var(--line)}
.fm-preview-top{text-align:right;padding:4px 10px;background:var(--surface-soft,#f8f5f0)}
.fm-preview :deep(.fp){flex:1;min-height:0}
.fm-status{display:flex;align-items:center;gap:8px;padding:9px 16px;border-top:1px solid var(--line);color:var(--muted);font-size:11px;min-height:38px}
.fm-status>span{flex:1}
.fm-error{margin:0;padding:8px 16px;color:var(--danger,#b43b2f);font-size:13px}
.fm-upload{display:flex;align-items:center;gap:8px;padding:8px 16px;font-size:12px}
.fm-upload>span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
.fm-upload progress{max-width:100px;width:20%;accent-color:var(--ink)}
.fm-session-list,.fm-trash{width:100%;padding:16px;overflow:auto}
.fm-session-list>input{width:100%;margin-bottom:14px}
.fm-session{display:flex;align-items:center;gap:12px;width:100%;border:0;border-bottom:1px solid var(--line);padding:14px 6px;background:transparent;color:inherit;text-align:left;cursor:pointer}
.fm-session>span:nth-child(2){flex:1;min-width:0}
.fm-session strong{overflow-wrap:anywhere;font-weight:500;font-size:14px}
.fm-session small{display:block;font-size:11px;color:var(--muted);overflow-wrap:anywhere;margin-top:4px}
.fm-session>span:last-child{font-size:12px;color:var(--muted)}
.fm-trash-row{display:flex;align-items:center;gap:10px;padding:12px 0;border-bottom:1px solid var(--line);flex-wrap:wrap}
.fm-trash-row>div{flex:1;min-width:120px}
.fm-trash-row small{display:block;color:var(--muted);font-size:11px;overflow-wrap:anywhere}
.fm-trash-row strong{font-size:13px;font-weight:500}
.fm-load-more{display:block;margin:15px auto}
.fm-nav-toggle{display:none}
.fm-menu{position:fixed;z-index:160;max-height:min(330px,90dvh);overflow-y:auto;background:var(--surface,#fff);border:1px solid var(--line);border-radius:9px;padding:5px;box-shadow:0 8px 28px #0002;min-width:175px}
.fm-menu button{display:block;width:100%;border:0;background:transparent;text-align:left;padding:8px 12px;font-size:13px;color:var(--ink);border-radius:5px;cursor:pointer}
.fm-menu button:hover{background:var(--paper,#eee8dc)}
.fm-menu button:disabled{opacity:.4;cursor:default}
.fm.compact{border:0;border-radius:0;min-height:0;width:100%;height:100%}
.compact .fm-heading{padding:12px}
.compact .fm-heading strong{font-size:14px}
.compact .fm-sidebar{display:none}
.compact.nav-open .fm-sidebar{display:flex}
.compact .fm-nav-toggle{display:block}
.compact .fm-list-head,.compact .fm-date,.compact .fm-size{display:none}
.compact .fm-list .fm-file{grid-template-columns:18px minmax(0,1fr) 24px;padding:7px 3px;gap:5px}
.compact .fm-toolbar{padding-left:10px;padding-right:10px}
.compact .fm-navigation{padding:6px}
.compact .fm-toolbar{gap:8px}
.compact .fm-heading-actions{gap:0}
.compact .fm-heading-actions .btn{padding:5px}
.compact .fm-breadcrumb{font-size:11px}
.compact .fm-breadcrumb button{max-width:130px}
.compact .fm-selection{padding:8px;font-size:11px}
.compact .fm-selection .fm-small{font-size:11px;padding:3px}
.fm-modal-overlay{position:fixed;inset:0;z-index:180;display:flex;align-items:center;justify-content:center;padding:24px;background:#201c1866;backdrop-filter:blur(3px)}
.fm-preview-modal{width:min(1100px,100%);height:min(850px,90vh);background:var(--surface,#fff);border-radius:12px;overflow:hidden;box-shadow:0 20px 70px #0003}
.fm-dialog{width:min(480px,100%);max-height:85vh;overflow:auto;background:var(--surface,#fff);color:var(--ink);border:1px solid var(--line);border-radius:12px;padding:20px;box-shadow:0 20px 70px #0003}
.fm-dialog header,.fm-dialog footer{display:flex;align-items:center;justify-content:space-between;gap:8px}
.fm-dialog footer{justify-content:flex-end;margin-top:20px;flex-wrap:wrap}
.fm-dialog label{display:grid;gap:8px;font-size:13px;margin-top:16px}
.fm-dialog p{font-size:13px;line-height:1.7}
@container files (max-width:1150px){.fm-preview{width:43%;min-width:250px}
.fm:has(.fm-preview) .fm-date,.fm:has(.fm-preview) .fm-size{display:none}
.fm:has(.fm-preview) .fm-list .fm-file,.fm:has(.fm-preview) .fm-list-head{grid-template-columns:20px minmax(0,1fr) 24px}
.fm:has(.fm-preview) .fm-list-head span:nth-child(3),.fm:has(.fm-preview) .fm-list-head span:nth-child(4){display:none}}
@container files (max-width:800px){.fm-sidebar{display:none}
.fm.nav-open .fm-sidebar{display:flex;width:min(240px, 78%);position:absolute;inset:0 auto 0 0;z-index:16;box-shadow:5px 0 22px #2119081a}
.fm.nav-open .fm-nav-backdrop{display:block;position:absolute;inset:0;z-index:15;border:0;background:#201c181c}
.fm-title small{display:none}
.fm-heading .fm-search{flex-basis: min(54%, 260px)}
.fm-nav-toggle{display:block}
.fm-preview{position:absolute;inset:10px;width:auto;z-index:15;background:var(--surface,#fff);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.fm-date{display:none}
.fm-list-head,.fm-list .fm-file{grid-template-columns:20px minmax(0,1fr) 55px 24px}
.fm-list-head span:nth-child(3){display:none}
.fm-heading{padding:14px}
.fm-navigation,.fm-toolbar{padding-left:10px;padding-right:10px}
.fm-modal-overlay{padding:12px}}
@container files (max-width: 520px) {
  .fm-breadcrumb > :not(:last-child) { display:none; }
  .fm-breadcrumb button:last-child { max-width:100%; }
  .fm-navigation .btn { padding-inline:8px; }
  .fm-tools .btn { padding-inline:9px; }
}
.fm-nav-backdrop{display:none}
.fm-options :is(select, .fm-small), .fm-path-button, .fm-heading-actions .btn { flex: none; border: 1px solid var(--line); background-color: var(--card); border-radius: 7px; height: 34px; padding-block: 4px; padding-inline-start: 10px; font-size: 12.5px; cursor: pointer; }
.fm-options .fm-small, .fm-path-button { padding-inline-end: 10px; }
.fm-options :is(select,button):hover, .fm-path-button:hover, .fm-heading-actions .btn:hover { background-color: var(--paper); }
.fm-breadcrumb { flex: 1; min-width: 0; overflow-x: auto; flex-wrap: nowrap; align-items: center; } .fm-breadcrumb button { flex-shrink: 0; }
</style>
