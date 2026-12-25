<script setup lang="ts">
import { t } from "../../i18n";
type Change = { field: string; before: unknown; after: unknown };
type Step = { id: string; label: string; fields: Change[] };
defineProps<{ version: number; diff: { meta?: Change[]; added: Step[]; removed: Step[]; order: Change[]; changed: Step[]; unchanged: number } }>();

function fieldName(key: string): string {
  const names: Record<string, string> = {
    title: t("studio.diff.title"), goal: t("studio.diff.goal"), goals: t("studio.diff.goal"),
    select: t("studio.diff.select"), available_when: t("studio.diff.available"),
    domain: t("studio.diff.domain"), tags: t("studio.diff.tags"), trigger_hint: t("studio.diff.trigger"),
    visibility: t("studio.diff.visibility"), opening_fields: t("studio.diff.opening"),
    starter_skills: t("studio.diff.skills"), readonly_tools: t("studio.diff.tools"),
    name: t("studio.diff.name"), required: t("studio.diff.required"),
    prompt: t("studio.diff.prompt"), description: t("studio.diff.description"), label: t("studio.diff.label"),
    skill: t("studio.diff.skill"), confirm: t("studio.diff.confirm"), expected_files: t("studio.diff.files"),
    capabilities: t("studio.diff.capabilities"), handler: t("studio.diff.handler"), connector_tool: t("studio.diff.handler"),
    optional: t("studio.diff.optional"), stoppable: t("studio.diff.stoppable"),
  };
  const route = /^routes\.(.+)\.([^.]+)$/.exec(key);
  if (route) return route[1] + " · " + fieldName(route[2]);
  return names[key] || key;
}
function show(value: unknown): string {
  if (typeof value === "boolean") return t(value ? "studio.diff.yes" : "studio.diff.no");
  if (Array.isArray(value)) return value.map(show).join(" · ") || "—";
  if (value && typeof value === "object") {
    return Object.entries(value).map(([key, v]) => fieldName(key) + " " + show(v)).join(" / ");
  }
  return value == null || value === "" ? "—" : String(value);
}
</script>

<template>
  <details class="change-review">
    <summary>{{ t("studio.diff.head", { version, changed: (diff.meta?.length || 0) + diff.order.length + diff.changed.length + diff.added.length + diff.removed.length, unchanged: diff.unchanged }) }}</summary>
    <section v-if="diff.meta?.length">
      <strong>{{ t("studio.diff.meta") }}</strong>
      <div v-for="change in diff.meta" :key="change.field">
        <small>{{ fieldName(change.field) }}</small>
        <del>{{ show(change.before) }}</del>
        <ins>{{ show(change.after) }}</ins>
      </div>
    </section>
    <div v-for="s in diff.added" :key="'+' + s.id"><ins>＋ {{ s.label }}</ins></div>
    <div v-for="s in diff.removed" :key="'-' + s.id"><del>− {{ s.label }}</del></div>
    <div v-for="r in diff.order" :key="r.field">
      <strong>{{ t("studio.diff.order") }} · {{ r.field }}</strong>
      <del>{{ show(r.before) }}</del><ins>{{ show(r.after) }}</ins>
    </div>
    <section v-for="s in diff.changed" :key="s.id">
      <strong>{{ s.label }}</strong>
      <div v-for="change in s.fields" :key="change.field">
        <small>{{ fieldName(change.field) }}</small>
        <del>{{ show(change.before) }}</del>
        <ins>{{ show(change.after) }}</ins>
      </div>
    </section>
  </details>
</template>

<style scoped>
.change-review { margin: 6px 0; padding: 8px 12px; font-size: 13px; overflow-wrap: anywhere; max-height: 36vh; overflow: auto; }
summary { cursor: pointer; font-weight: 600; }
section, .change-review > div { margin-top: 10px; }
ins, del { display: block; padding: 4px 8px; margin: 3px 0; border-radius: 5px; white-space: pre-wrap; }
ins { background: #e9f5ec; color: #1c643f; text-decoration: none; }
del { background: #fff0ef; color: #9e3434; }
</style>
