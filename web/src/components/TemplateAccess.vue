<script setup lang="ts">
import { onMounted, ref } from "vue";
import { request } from "../api";
import { groups, memberNames, templateTags, type Group, type Policy } from "../directory";
import { t } from "../i18n";
import DetailDrawer from "./DetailDrawer.vue";
const props = defineProps<{ path: string; title: string }>();
const emit = defineEmits<{ close: []; saved: [] }>();
const policy = ref<Policy>(), teams = ref<Group[]>([]), people = ref<string[]>([]);
const labelText = ref(""), search = ref(""), error = ref(""), busy = ref(false);
onMounted(async () => {
  try {
    const [p,g,m] = await Promise.all([request<Policy>(props.path), groups(), memberNames()]);
    policy.value = p; teams.value = g; people.value = m; labelText.value = p.tags.join(t("studio.common.commaSep"));
  } catch (e) { error.value = e instanceof Error ? e.message : String(e); }
});
async function save() {
  busy.value = true; error.value = "";
  try {
    const tags = templateTags(labelText.value);
    if (!tags) { error.value = t("studio.access.tagsLimit"); return; }
    await request(props.path, { method: "PUT", body: JSON.stringify({...policy.value, tags}) });
    emit("saved"); emit("close");
  } catch (e) { error.value = e instanceof Error ? e.message : String(e); } finally { busy.value = false; }
}
</script>
<template>
  <DetailDrawer :title="title" :eyebrow="t('studio.access.eyebrow')" @close="emit('close')">
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div v-if="policy" class="form-grid">
      <p class="visibility-callout" :class="{ 'is-private': policy.visibility === 'private' }">
        {{ t(policy.visibility === "private" ? "work.opening.privateDialogue" : "work.opening.sharedDialogue") }}
      </p>
      <label class="field">{{ t("studio.access.tagsLabel") }}<input v-model="labelText" :placeholder="t('studio.access.tagsPlaceholder')"></label>
      <label class="field">{{ t("studio.access.accessModeLabel") }}<select v-model="policy.access_mode"><option value="all">{{ t("studio.access.modeAll") }}</option><option value="scoped">{{ t("studio.access.modeScoped") }}</option></select></label>
      <template v-if="policy.access_mode === 'scoped'">
        <fieldset><legend>{{ t("studio.access.groupsLegend") }}</legend><label v-for="g in teams" :key="g.id" class="choice"><input v-model="policy.allowed_groups" type="checkbox" :value="g.id"> {{ g.name }}</label><small v-if="!teams.length">{{ t("studio.access.noGroups") }}</small></fieldset>
        <fieldset><legend>{{ t("studio.access.directLegend") }}</legend><input v-model="search" type="search" :placeholder="t('studio.access.searchActorPlaceholder')"><div class="choices"><label v-for="name in people.filter(n => n.includes(search))" :key="name" class="choice"><input v-model="policy.allowed_actors" type="checkbox" :value="name"> {{ name }}</label></div></fieldset>
      </template>
      <p class="hint">{{ t("studio.access.saveHint") }}</p>
    </div>
    <template #footer><button class="btn primary" :disabled="busy || !policy" @click="save">{{ t("studio.access.saveBtn") }}</button></template>
  </DetailDrawer>
</template>
<style scoped>.choice{display:inline-flex;align-items:center;gap:6px;margin:5px 12px 5px 0}.choices{max-height:32vh;overflow:auto}fieldset{border:1px solid var(--line);border-radius:8px;padding:12px}.visibility-callout{margin:0;padding:8px 10px;border-radius:8px;font-size:12.5px;line-height:1.5;background:rgba(120,113,108,0.08);color:var(--muted)}.visibility-callout.is-private{background:rgba(182,124,52,0.12);color:#7a4814}</style>
