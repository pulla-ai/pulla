<script setup lang="ts">
import ReceiptPanel from "./ReceiptPanel.vue";
import NavIcon from "../NavIcon.vue";
import { validFiles } from "../../utils/fileContract";
import { computed, nextTick, ref, watch } from "vue";
import { t } from "../../i18n";
import type { Order } from "../../workApi";
type Slot = Record<string, any>;
const props = defineProps<{
  lamps: Slot[];
  route?: Slot;
  sources?: Record<string, string>;
  order?: Order;
  flash: string[];
  busy: boolean;
  cascade: number;
}>();
const emit = defineEmits<{
  inspect: [id: string];
  add: [kind: string, index: number];
  move: [from: string, to: string];
  mention: [text: string];
  undo: [];
  perform: [op: string, step: string, delayed?: boolean, handler?: string, selection?: import("../../workApi").ReceiptSelection];
  "apply-archetype": [name: "review" | "closed_loop"];
  "open-materials": [];
}>();
const adding = ref(false),
  dragged = ref(""),
  over = ref("");
const menu = ref<HTMLElement>();
async function toggleMenu() {
  adding.value = !adding.value;
  if (adding.value) {
    await nextTick();
    menu.value?.scrollIntoView({ block: "nearest" });
  }
}
watch(
  () => [props.order?.order_id, props.route?.id],
  () => {
    adding.value = false;
  },
);
const rows = computed(() => Object.fromEntries((props.order?.steps || []).map((s) => [s.id, s])));
const labels = computed<Record<string, string>>(() => ({
  grey: t("studio.canvas.stateGrey"),
  todo: t("studio.canvas.stateTodo"),
  waiting: t("studio.canvas.stateWaiting"),
  pending: t("studio.canvas.statePending"),
  done: t("studio.canvas.stateDone"),
  skipped: t("studio.canvas.stateSkipped"),
}));
const addOptions = computed(() => [
  { kind: "sub_order", title: t("work.sub.kind"), desc: t("work.sub.contract") },
  { kind: "delivery", title: t("studio.canvas.addDeliveryTitle"), desc: t("studio.canvas.addDeliveryDesc") },
  { kind: "external", title: t("studio.canvas.addExternalTitle"), desc: t("studio.canvas.addExternalDesc") },
]);
const types = computed<Record<string, string>>(() => ({
  sub_order: t("work.sub.kind"),
  delivery: t("studio.canvas.typeDelivery"),
  capture: t("studio.canvas.typeCapture"),
  action: t("studio.canvas.typeAction"),
}));
function state(id: string) {
  if (props.order?.frozen?.step === id) return "pending";
  if (props.order?.preview?.step === id || rows.value[id]?.waiting_confirm) return "waiting";
  return rows.value[id]?.state || "";
}
function begin(e: DragEvent, id: string) {
  if (!e.dataTransfer) return;
  dragged.value = id;
  e.dataTransfer.effectAllowed = "move";
  e.dataTransfer.setData("text/plain", id);
}
function drop(e: DragEvent, id: string) {
  if (!dragged.value) return;
  e.preventDefault();
  e.stopPropagation();
  emit("move", dragged.value, id);
  dragged.value = over.value = "";
}
function add(kind: string, idx: number) {
  adding.value = false;
  emit("add", kind, idx);
}
function inspect(id: string) {
  if (!props.order && !props.busy) emit("inspect", id);
}
</script>
<template>
  <div class="lamp-canvas" :class="order ? 'mode-trial' : 'mode-design'">
    <div class="lamp-column">
      <section v-if="!order && !lamps.length" class="empty-guide">
        <h3>{{ t("studio.canvas.emptyTitle") }}</h3>
        <p class="muted">
          {{ t("studio.canvas.emptyDesc") }}
        </p>
        <div class="guide-grid">
          <button
            type="button"
            class="guide-card"
            :disabled="busy"
            @click="emit('apply-archetype', 'review')"
          >
            <strong>{{ t("studio.canvas.guideReviewTitle") }}</strong>
            <span>{{ t("studio.canvas.guideReviewDesc") }}</span>
          </button>
          <button
            type="button"
            class="guide-card"
            :disabled="busy"
            @click="emit('apply-archetype', 'closed_loop')"
          >
            <strong>{{ t("studio.canvas.guideLoopTitle") }}</strong>
            <span>{{ t("studio.canvas.guideLoopDesc") }}</span>
          </button>
          <button
            type="button"
            class="guide-card"
            :disabled="busy"
            @click="emit('open-materials')"
          >
            <strong>{{ t("studio.canvas.guideMaterialsTitle") }}</strong>
            <span>{{ t("studio.canvas.guideMaterialsDesc") }}</span>
          </button>
          <button
            type="button"
            class="guide-card"
            :disabled="busy"
            @click="emit('mention', t('studio.canvas.guideSandboxPrompt'))"
          >
            <strong>{{ t("studio.canvas.guideSandboxTitle") }}</strong>
            <span>{{ t("studio.canvas.guideSandboxDesc") }}</span>
          </button>
        </div>
      </section>
      <template v-for="(s, i) in lamps" :key="s.id">
        <div
          v-if="i"
          class="connector"
          :class="{ lit: order && ['done', 'skipped'].includes(state(lamps[i - 1].id)) }"
        >
          <button
            v-if="!order"
            class="insert-btn"
            :aria-label="t('studio.canvas.insertBeforeAria', { label: s.label })"
            :disabled="busy"
            @click="add('delivery', i)"
          >
            ＋
          </button>
        </div>
        <article
          :id="'pod-' + s.id"
          class="lamp-pod"
          :class="[
            'st-' + state(s.id),
            {
              'sealed-pod': ['capture', 'action'].includes(s.kind),
              'invalid-files': !order && s.kind !== 'sub_order' && !validFiles(s.expected_files),
              'agent-flash': flash.includes(s.id),
              dragging: dragged === s.id,
              'drag-over': dragged && over === s.id && dragged !== s.id,
              cascading: order && cascade >= 0 && i > cascade,
            },
          ]"
          :style="{
            '--cascade-delay': order && cascade >= 0 && i > cascade ? (i - cascade) * 100 + 'ms' : '0ms',
          }"
          :draggable="!order && !busy"
          @dragstart="begin($event, s.id)"
          @dragover.prevent="over = s.id"
          @drop="drop($event, s.id)"
          @dragend="dragged = over = ''"
          @click="inspect(s.id)"
        >
          <div class="bulb-col">
            <span class="bulb" :class="'kind-' + (s.kind || 'delivery')">{{
              state(s.id) === "done" ? "✓" : state(s.id) === "skipped" ? "↷" : i + 1
            }}</span>
            <span class="drag-hint" v-if="!order">⠿</span>
          </div>
          <div class="pod-main">
            <div class="pod-top">
              <button v-if="!order" class="pod-title" @click.stop="inspect(s.id)">
                {{ s.label || t("studio.canvas.untitledStep") }}</button
              ><strong v-else class="pod-title">{{ s.label }}</strong>
              <span v-if="order" class="pod-state-label">{{ labels[state(s.id)] }}</span>
            </div>
            <p class="pod-desc">{{ s.description || t("studio.canvas.emptyStepDesc") }}</p>
            <div v-if="!order" class="pod-badges">
              <span class="badge" :class="s.kind === 'delivery' ? 'soft' : 'seal'"><NavIcon v-if="['capture', 'action'].includes(s.kind)" name="lock" :size="11" />{{
                types[s.kind || "delivery"]
              }}</span>
              <span v-if="(s.capabilities?.length || 0) > 1" class="badge seal">{{
                t("studio.board.canvasCapCount", { count: s.capabilities.length })
              }}</span>
              <span v-if="s.kind === 'action' || route?.confirm?.includes(s.id)" class="badge confirm"
                >{{ t("studio.canvas.badgeConfirm") }}</span
              >
              <span v-if="s.optional" class="badge soft">{{ t("studio.canvas.badgeOptional") }}</span
              ><span v-if="s.stoppable" class="badge good">{{ t("studio.canvas.badgeStoppable") }}</span>
              <span v-if="s.skill" class="badge soft"><NavIcon name="skills" :size="11" />{{ s.skill }}</span>
              <span v-if="s.prompt" class="badge soft"><NavIcon name="file-text" :size="11" />{{ t("studio.board.canvasPromptBadge") }}</span>
              <span v-if="sources?.[s.id]" class="badge source">{{ sources[s.id] }}</span>
            </div>
            <div v-else-if="state(s.id) === 'todo'" class="trial-box trial-btns">
              <ReceiptPanel v-if="rows[s.id]?.receipts?.length" :step="rows[s.id]" editable rehearsal :busy="busy"
                @adopt="emit('perform', 'complete', s.id, false, undefined, $event)" />
              <template v-if="(rows[s.id]?.capabilities?.length || 0) > 1">
                <button v-for="cap in rows[s.id].capabilities" :key="cap.handler" class="btn warm sm"
                  :disabled="busy"
                  @click="emit('perform', cap.kind === 'capture' ? 'capture' : 'prepare', s.id, false, cap.handler)">
                  {{ cap.title || cap.handler }} · {{ t(rows[s.id].receipts?.some(e => e.handler === cap.handler)
                    ? "studio.canvas.attempted" : cap.kind === "capture" ? "studio.canvas.tryRead" : "studio.canvas.tryWrite") }}
                </button>
                <button v-if="rows[s.id].step_open && rows[s.id].executions?.length" class="btn primary sm"
                  :disabled="busy" @click="emit('perform', 'complete', s.id)">{{ t("studio.canvas.endStep") }}</button>
              </template>
              <button v-else-if="s.kind === 'sub_order'" class="btn warm sm" :disabled="busy" @click="emit('perform', 'sub-order', s.id)">{{ t('work.sub.simulate') }}</button>
              <button
                v-else-if="s.kind === 'capture'"
                class="btn warm sm"
                :disabled="busy"
                @click="emit('perform', 'capture', s.id)"
              >
                {{ t("studio.canvas.trialCaptureBtn") }}
              </button>
              <button
                v-else-if="s.kind === 'action'"
                class="btn warm sm"
                :disabled="busy"
                @click="emit('perform', 'prepare', s.id)"
              >
                {{ t("studio.canvas.trialPrepareBtn") }}
              </button>
              <button v-else class="btn warm sm" :disabled="busy" @click="emit('perform', 'deliver', s.id)">
                {{ t("studio.canvas.trialDeliverBtn") }}
              </button>
              <button
                v-if="s.optional"
                class="btn sm"
                :disabled="busy"
                @click="emit('perform', 'skip', s.id)"
              >
                {{ t("studio.canvas.trialSkipBtn") }}
              </button>
            </div>
            <div v-else-if="state(s.id) === 'waiting'" class="trial-box">
              <template v-if="order.preview?.step === s.id"
                ><p>{{ order.preview?.capability_title || order.preview?.handler }} {{ t("studio.canvas.trialPreviewLabel", { summary: String(order.preview?.prepared.summary || "") }) }}</p>
                <div class="trial-btns">
                  <button class="btn primary sm" :disabled="busy" @click="emit('perform', 'submit', s.id)">
                    {{ t("studio.canvas.trialConfirmRunBtn") }}
                  </button>
                  <button class="btn sm" :disabled="busy" @click="emit('perform', 'submit', s.id, true)">
                    {{ t("studio.canvas.trialSimulatePendingBtn") }}
                  </button>
                </div></template
              >
              <template v-else
                ><p>
                  {{ t("studio.canvas.trialReceivedNotice", { files: rows[s.id]?.files.map((f) => f.filename).join(t("studio.common.listSep")) || t("studio.canvas.trialDeliverableFallback") }) }}
                </p>
                <button class="btn primary sm" :disabled="busy" @click="emit('perform', 'confirm', s.id)">
                  {{ t("studio.canvas.trialConfirmDeliveryBtn") }}
                </button></template
              >
            </div>
            <div v-else-if="state(s.id) === 'pending'" class="trial-box">
              <p>{{ t("studio.canvas.trialPendingNotice") }}</p>
              <button class="btn primary sm" :disabled="busy" @click="emit('perform', 'reconcile', s.id)">
                {{ t("studio.canvas.trialReconcileBtn") }}
              </button>
            </div>
            <button
              v-else-if="['done', 'skipped'].includes(state(s.id))"
              class="relight"
              :disabled="busy || !!order.frozen"
              @click="emit('perform', 'redo', s.id)"
            >
              <NavIcon name="refresh" :size="12" />{{ t("studio.canvas.trialRedoBtn") }}
            </button>
          </div>
          <div v-if="!order" class="pod-hover-actions">
            <button
              class="micro-pill"
              @click.stop="emit('mention', t('studio.canvas.mentionNumberedStep', { index: i + 1, label: s.label, id: s.id }))"
            >
              {{ t("studio.canvas.mentionBtn") }}
            </button>
            <button
              v-if="flash.includes(s.id)"
              class="micro-pill undo"
              :disabled="busy"
              @click.stop="emit('undo')"
            >
              {{ t("studio.canvas.assistantUpdatedUndo") }}
            </button>
          </div>
        </article>
      </template>
      <template v-if="!order"
        ><div v-if="lamps.length" class="connector"></div>
        <div class="add-lamp-wrap">
          <button class="add-lamp-btn" :disabled="busy" :aria-expanded="adding" @click="toggleMenu">
            <span class="mini-bulb">＋</span>{{ t("studio.canvas.addStepBtn") }}
          </button>
          <div v-if="adding" ref="menu" class="add-menu">
            <button
              v-for="opt in addOptions"
              :key="opt.kind"
              type="button"
              class="add-choice"
              @click="add(opt.kind, lamps.length)"
            >
              <strong>{{ opt.title }}</strong>
              <small>{{ opt.desc }}</small>
            </button>
          </div>
        </div></template
      >
    </div>
  </div>
</template>
<style scoped src="./lamp-canvas.css"></style>
<style scoped>
.lamp-pod.invalid-files { border-color: var(--danger); box-shadow: 0 0 0 2px #b4372f18; }
.empty-guide {
  width: 100%;
  background: rgba(255, 255, 255, 0.88);
  border: 1px dashed #d8ccb8;
  border-radius: 18px;
  padding: 20px 18px;
  margin-bottom: 14px;
  text-align: left;
}
.empty-guide h3 {
  margin: 0;
  font-size: 16px;
  color: var(--ink);
}
.empty-guide > p {
  margin: 6px 0 14px;
  font-size: 12.5px;
  line-height: 1.5;
}
.guide-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 8px;
}
.guide-card {
  display: grid;
  gap: 4px;
  text-align: left;
  padding: 11px 12px;
  border-radius: 12px;
  border: 1px solid #e7dfd0;
  background: #fff;
  cursor: pointer;
  transition: border-color 0.14s ease, transform 0.12s ease, box-shadow 0.14s ease;
}
.guide-card:hover:not(:disabled) {
  border-color: rgba(138, 75, 18, 0.45);
  background: #fffdf9;
  box-shadow: 0 4px 12px rgba(28, 25, 20, 0.06);
  transform: translateY(-1px);
}
.guide-card strong {
  font-size: 13px;
  color: var(--ink);
}
.guide-card span {
  font-size: 11.5px;
  line-height: 1.45;
  color: var(--muted);
}
</style>
