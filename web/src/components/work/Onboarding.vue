<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { request } from "../../api";
import type { Order } from "../../workApi";
import { t } from "../../i18n";

type Guide = { visible: boolean; model_ok?: boolean; demos_ok?: boolean; started?: boolean;
  orders?: Record<string, Order>; sources?: { name: string; text: string }[]; confirm_token?: string };
const router = useRouter();
const emit = defineEmits<{ imported: [] }>();
const state = ref<Guide>({ visible: false });
const collapsed = ref(false), busy = ref(false), error = ref(""), token = ref("");
const kind = ref("demo_release_delivery"), editing = ref(""), draft = ref("");
const release = computed(() => kind.value === "demo_release_delivery");
const order = computed(() => state.value.orders?.[kind.value]);
const demoChoices = computed(() => ({
  demo_release_delivery: t("onboarding.demoRelease"),
  demo_expense_booking: t("onboarding.demoExpense"),
}));
const files: Record<string,string> = { changes: "changelog.md", notes: "release_notes.md", summary: "delivery_summary.md" };
async function load() { state.value = await request<Guide>("/api/onboarding/status"); }
onMounted(() => { load().catch(() => {}); });
async function act(op: string, extra: Record<string,unknown> = {}) {
  if (busy.value) return false;
  error.value = ""; busy.value = true;
  try {
    state.value = await request<Guide>("/api/onboarding", { method: "POST",
      body: JSON.stringify({ op, kind: kind.value, revision: order.value?.revision, ...extra }) });
    token.value = state.value.confirm_token || "";
    editing.value = "";
    if (op === "import") emit("imported");
    return true;
  } catch (e) { error.value = e instanceof Error ? e.message : t("onboarding.actionFailed"); return false; }
  finally { busy.value = false; }
}
async function edit(step: string) {
  if (!order.value) return;
  const steps = order.value.steps;
  const index = steps.findIndex(s => s.id === step);
  const source = steps[index].files?.[0] || steps[index-1]?.files?.[0];
  let text = (state.value.sources || []).map(s => s.text).join("\n");
  if (source) {
    try {
      const base = "/api/work/" + encodeURIComponent(kind.value) + "/" + encodeURIComponent(order.value.order_id);
      const response = await request<{text: string}>(base + "/artifacts/" + source.sha256 + "/text");
      text = response.text;
    } catch (e) { error.value = e instanceof Error ? e.message : t("onboarding.readDeliverableFailed"); return; }
  }
  draft.value = steps[index].files?.length ? text : "# " + steps[index].label + "\n\n" + text;
  editing.value = step;
}
async function start(path: string) { if (await act("start")) await router.push(path); }
</script>
<template>
  <section v-if="state.visible" class="card-block guide">
    <header><strong>{{ t("onboarding.title") }}</strong><span><button class="btn ghost" @click="collapsed=!collapsed">{{ collapsed ? t("onboarding.expand") : t("onboarding.collapse") }}</button>
      <button class="btn ghost" :disabled="busy" @click="act('dismiss')">{{ t("onboarding.skip") }}</button></span></header>
    <div v-if="!collapsed" class="guide-body">
      <section><h3>{{ t("onboarding.step1Title") }} <small v-if="state.model_ok">{{ t("onboarding.verified") }}</small></h3>
        <p>{{ t("onboarding.step1Desc") }}</p>
        <RouterLink to="/admin/settings?tab=model">{{ t("onboarding.configureModel") }}</RouterLink></section>
      <section><h3>{{ t("onboarding.step2Title") }} <small v-if="state.demos_ok">{{ t("onboarding.completed") }}</small></h3>
        <button v-if="!order" class="btn primary" :disabled="busy" @click="act('import')">{{ t("onboarding.importDemos") }}</button>
        <template v-else><div class="choices"><button v-for="(label,key) in demoChoices"
          :aria-pressed="kind===key" class="btn" :disabled="busy" @click="kind=String(key); editing=''; token=''">{{ label }}</button></div>
          <template v-if="release"><details><summary>{{ t("onboarding.sourceMaterials") }}</summary><article v-for="s in state.sources" :key="s.name"><b>{{s.name}}</b><pre>{{s.text}}</pre></article></details>
            <div v-for="s in order.steps" :key="s.id" class="file-step"><span>{{files[s.id]}}</span>
              <button class="btn ghost" :disabled="busy || !['done','todo'].includes(s.state)" @click="edit(s.id)">{{ s.state === "done" ? t("onboarding.viewEdit") : t("onboarding.fillFile") }}</button></div>
            <template v-if="editing"><label class="field">{{files[editing]}}<textarea v-model="draft" rows="5"/></label>
              <button class="btn primary" :disabled="busy || !draft.trim()" @click="act('deliver',{step:editing,text:draft})">{{ t("onboarding.saveDeliverable") }}</button></template>
          </template>
          <template v-else><p>{{ t("onboarding.expenseDesc") }}</p>
            <button v-if="order.steps[0].state!=='done'" class="btn" :disabled="busy" @click="act('budget')">{{ t("onboarding.readBudget") }}</button>
            <button v-else-if="!order.goal_met && !token" class="btn" :disabled="busy" @click="act('prepare')">{{ t("onboarding.checkAmount") }}</button>
            <button v-if="token" class="btn primary" :disabled="busy" @click="act('confirm',{token})">{{ t("onboarding.confirmAndArchive") }}</button>
            <p v-if="order.goal_met">{{ t("onboarding.bookedNotice") }}</p>
          </template>
          <RouterLink :to="{path:'/ledger',query:{kind,order:order.order_id,tab:'mine'}}">{{ t("onboarding.viewOrderAndOriginals") }}</RouterLink>
        </template></section>
      <section><h3>{{ t("onboarding.step3Title") }}</h3><button class="btn" @click="start('/admin/templates')">{{ t("onboarding.designTemplates") }}</button>
        <button class="btn" @click="start('/admin/connectors')">{{ t("onboarding.connectEnterprise") }}</button></section>
    </div>
    <p v-if="error" class="error" role="alert">{{error}}</p>
  </section>
</template>
<style scoped>
.guide { margin: 16px 0; }
.guide header,.file-step,.choices {display:flex;align-items:center;justify-content:space-between;gap:6px}
.guide-body {display:grid;grid-template-columns:1fr 1.6fr 1fr;gap:20px;margin-top:12px}
.guide-body section {min-width:0}
.guide p,.guide details {font-size:13px;color:var(--muted);line-height:1.6;margin:8px 0}
.guide pre {white-space:pre-wrap;overflow-wrap:anywhere}
.guide a,.guide small {font-size:13px;color:var(--seal)}
.choices {justify-content:flex-start}.choices [aria-pressed=true]{background:var(--line)}
@media(max-width:900px){.guide-body{grid-template-columns:1fr}.guide header{flex-wrap:wrap}}
</style>
