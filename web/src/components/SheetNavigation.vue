<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { t } from "../i18n";
import type { SheetWindow } from "../workApi";
const props = defineProps<{ page: SheetWindow; busy: boolean }>();
const emit = defineEmits<{ read: [offset: number, sheet: number, column: number, find: string] }>();
const query = ref("");
watch(() => props.page, p => { query.value = p.find || ""; }, { immediate: true });
const index = computed(() => props.page.sheets?.indexOf(props.page.sheet || "") ?? 0);
function search() { emit("read", 0, index.value, 0, query.value.trim()); }
function move(row = 0, col = 0) { emit("read", row, index.value, col, props.page.find || ""); }
</script>

<template>
  <div class="sheet-controls">
    <select v-if="(page.sheets?.length || 0) > 1" :value="index" :disabled="busy" :aria-label="t('files.sheetAria')"
      @change="emit('read', 0, ($event.target as HTMLSelectElement).selectedIndex, 0, '')">
      <option v-for="(s, i) in page.sheets" :key="s" :value="i">{{ s }}</option>
    </select>
    <input v-model="query" type="search" :disabled="busy" :placeholder="t('work.sheet.find')" :aria-label="t('work.sheet.find')"
      @keydown.enter.stop.prevent="search" />
    <button class="btn compact" type="button" :disabled="busy" @click="search">{{ t("work.sheet.search") }}</button>
    <button v-if="page.offset || page.column" class="btn ghost compact" type="button" :disabled="busy"
      @click="emit('read', 0, index, 0, '')">{{ t("work.sheet.reset") }}</button>
    <button v-else-if="page.find" class="btn ghost compact" type="button" :disabled="busy"
      @click="emit('read', 0, index, 0, '')">{{ t("work.sheet.clearFilter") }}</button>
    <button v-if="page.next_offset != null" class="btn compact" type="button" :disabled="busy"
      @click="move(page.next_offset)">{{ t("work.sheet.rows") }}</button>
    <button v-if="page.column" class="btn compact" type="button" :disabled="busy"
      @click="move(page.offset, Math.max(0, page.column - 40))">{{ t("work.sheet.left") }}</button>
    <button v-if="page.next_column != null" class="btn compact" type="button" :disabled="busy"
      @click="move(page.offset, page.next_column)">{{ t("work.sheet.right") }}</button>
    <span v-if="page.row_numbers?.length === 0">{{ t('work.sheet.empty') }}</span>
    <span v-else>{{ t("work.sheet.from", { col: (page.column || 0) + 1 }) }}</span>
  </div>
</template>

<style scoped>
.sheet-controls { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin:6px 0 10px; font-size:12px; color:var(--muted); }
.sheet-controls input,.sheet-controls select { width:auto; min-width:0; max-width:100%; font:inherit; padding:6px 9px; }
.sheet-controls input { flex:1 1 125px; }
</style>
