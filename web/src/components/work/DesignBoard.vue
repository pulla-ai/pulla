<script setup lang="ts">
import { fileParts, validFiles } from "../../utils/fileContract";
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter, onBeforeRouteLeave, onBeforeRouteUpdate } from "vue-router";
import { api, request } from "../../api";
import { droppedFiles, relativeName } from "../../droppedFiles";
import { t } from "../../i18n";
import { domainText, post, type Order, type CatalogueItem } from "../../workApi";
import TemplateAccess from "../TemplateAccess.vue";
import LampCanvas from "./LampCanvas.vue";
import LampTrack from "./LampTrack.vue";
import SealedToolModal from "./SealedToolModal.vue";

type Config = Record<string, any>;
const props = defineProps<{ tid: string; sid: string; expanded: boolean }>();
const emit = defineEmits<{
  mention: [text: string];
  imported: [];
  assistant: [];
  resize: [];
  info: [
    value: {
      title: string;
      status: string;
      statusKind: "idle" | "saving" | "saved" | "danger";
      domain: string;
      currentVersion: number;
      lampCount: number;
    },
  ];
}>();

const router = useRouter();
const base = "/api/templates/" + props.tid;
const detail = ref<Config>({});
const draft = ref<Config>({ slots: [], routes: [], goals: {} });
const selected = ref("");
const routeId = ref("");
const drawer = ref("");
const bindingBusy = ref(false);
const accessOpen = ref(false);
const error = ref("");
const note = ref("");
const busy = ref(false);
const dirty = ref(false);
const saving = ref(false);
const conflict = ref(false);
const flash = ref<string[]>([]);

const route = computed(
  () => draft.value.routes.find((r: Config) => r.id === routeId.value) || draft.value.routes[0],
);
const lamps = computed<Config[]>(() =>
  (route.value?.steps || [])
    .map((id: string) => draft.value.slots.find((s: Config) => s.id === id))
    .filter(Boolean),
);
const lamp = computed(() => draft.value.slots.find((s: Config) => s.id === selected.value));
const priorSlots = computed<Config[]>(() => {
  if (!lamp.value) return [];
  const id = lamp.value.id;
  const routes = draft.value.routes.filter((r: Config) => r.steps.includes(id));
  return lamps.value.filter(s => routes.length && routes.every((r: Config) => r.steps.slice(0, r.steps.indexOf(id)).includes(s.id)));
});
const materials = ref<Config[]>([]);
const readonlySources = ref<Config[]>([]);
const subTemplates = ref<CatalogueItem[]>([]);
const subTemplate = computed(() => subTemplates.value.find(item => item.kind === lamp.value?.sub_kind));
const subWarnings = computed(() => [...(detail.value.warnings || []), ...(audit.value?.warnings || [])].filter((item, i, list) => list.findIndex(x => x.message === item.message) === i));
function selectSubTemplate(value: string) {
  lamp.value.sub_kind = value;
  lamp.value.sub_scope_map = {};
  delete lamp.value.sub_route;
}
function mapSubField(name: string, value: string) {
  lamp.value.sub_scope_map ||= {};
  if (value) lamp.value.sub_scope_map[name] = value;
  else delete lamp.value.sub_scope_map[name];
}
const skills = ref<{name: string; title: string}[]>([]);
const skillSearch = ref("");
const visibleSkills = computed(() => {
  const q = skillSearch.value.trim().toLowerCase();
  const list = skills.value.filter(s => s.name === lamp.value?.skill || (s.title + " " + s.name).toLowerCase().includes(q));
  const current = lamp.value?.skill;
  return current && !list.some(s => s.name === current) ? [{name: current, title: t("studio.board.skillDraftSelected")}, ...list] : list;
});
function capabilityName(slot?: Config) {
  if (!slot) return "";
  const ref = slot.connector_tool;
  return [audit.value?.connector_names?.[ref], audit.value?.capability_titles?.[ref]].filter(Boolean).join(" · ")
    || (slot.handler ? (slot.kind === "action" ? t("studio.board.capAction") : t("studio.board.capCapture")) : t("studio.board.capUnselected"));
}
function auditLabel(name: string) {
  const steps = draft.value.slots.filter((s: Config) => s.handler === name);
  return [...steps.map((s: Config) => s.label), capabilityName(steps[0])].filter(Boolean).join(" · ") || t("studio.board.capExternal");
}

const previewRouteId = ref("");
const previewGoal = ref("");
const previewScope = ref<Record<string, any>>({});
const meta = ref("");
const environment = ref("test");
const slotName = ref("");
const credKey = ref("token");
const credValue = ref("");
const credRaw = ref("");

const audit = ref<Config>();
const trial = ref<Order>();
const contractOrder = ref<Order>();
const trialScope = ref("{}");
const cascade = ref(-1);

let applying = false;
let alive = true;
let revision = 0;
let poll: ReturnType<typeof setInterval>;
let debounce: ReturnType<typeof setTimeout>;
let glow: ReturnType<typeof setTimeout>;
let pending: Promise<boolean> | undefined;

const clone = (v: any) => JSON.parse(JSON.stringify(v));

function apply(data: Config) {
  applying = true;
  detail.value = data;
  draft.value = {
    domain: "general",
    visibility: "enterprise_archive",
    opening_fields: [],
    readonly_tools: [],
    starter_skills: [],
    starter_skill_draft: { name: "", body: "" },
    ...clone(data.draft.body),
  };
  routeId.value = route.value?.id || "";
  if (!lamp.value && drawer.value === "lamp") drawer.value = "";
  if (data.materials) materials.value = data.materials;
  audit.value = data.audit;
  dirty.value = conflict.value = false;
  applying = false;
}

function showChange(data: Config, explicit: string[] = []) {
  const before = draft.value;
  const priorRoute = [...(route.value?.steps || [])];
  const priorConfirm = [...(route.value?.confirm || [])];
  apply(data);
  flash.value =
    data.draft.editor === "assistant"
      ? [
          ...new Set([
            ...explicit,
            ...lamps.value
              .filter(
                (s, i) =>
                  JSON.stringify(s) !== JSON.stringify(before.slots.find((o: Config) => o.id === s.id)) ||
                  priorRoute[i] !== s.id ||
                  priorConfirm.includes(s.id) !== (route.value.confirm || []).includes(s.id),
              )
              .map((s) => s.id),
          ]),
        ]
      : [];
  clearTimeout(glow);
  glow = setTimeout(() => (flash.value = []), 8500);
}

async function refresh(force = false) {
  const expected = detail.value.draft?.draft_no;
  if (!force && (busy.value || saving.value || trial.value)) return;
  try {
    const data = await api.getTemplate(props.tid);
    if (
      !alive ||
      expected !== detail.value.draft?.draft_no ||
      saving.value ||
      (!force && (busy.value || trial.value))
    ) {
      return;
    }
    if (force) {
      apply(data);
      error.value = "";
      return;
    }
    if (data.materials) materials.value = data.materials;
    if (data.draft.draft_no !== expected) {
      if (dirty.value) {
        conflict.value = true;
        error.value = t("studio.board.conflictError");
        return;
      }
      showChange(data);
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  }
}

const saveToast = ref(false);
let toastTimer: ReturnType<typeof setTimeout>;
async function drain() {
  saving.value = true;
  try {
    while (dirty.value && !conflict.value) {
      const change = revision;
      const data = await request<Config>(base + "/draft", {
        method: "PUT",
        body: JSON.stringify({ draft: draft.value, draft_no: detail.value.draft?.draft_no }),
      });
      saveToast.value = true;
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => saveToast.value = false, 2200);
      if (change === revision) apply(data);
      else detail.value = data;
    }
    return !dirty.value;
  } catch (e) {
    conflict.value = (e as { status?: number }).status === 409;
    error.value = e instanceof Error ? e.message : String(e);
    return false;
  } finally {
    saving.value = false;
    pending = undefined;
  }
}

async function finishSettings() {
  if (await save()) drawer.value = "";
}

function save(): Promise<boolean> {
  clearTimeout(debounce);
  if (pending) return pending;
  if (!dirty.value || conflict.value) return Promise.resolve(!dirty.value);
  pending = drain();
  return pending;
}

watch(
  draft,
  () => {
    if (applying) return;
    revision++;
    dirty.value = true;
    flash.value = [];
    clearTimeout(debounce);
    debounce = setTimeout(save, 350);
  },
  { deep: true, flush: "sync" },
);

const statusKind = computed<"idle" | "saving" | "saved" | "danger">(() =>
  !detail.value.id
    ? "idle"
    : conflict.value
      ? "danger"
      : saving.value || dirty.value
        ? "saving"
        : "saved",
);

const status = computed(() =>
  !detail.value.id
    ? t("studio.board.statusLoading")
    : conflict.value
      ? t("studio.board.statusConflict")
      : saving.value
        ? t("studio.board.statusSaving")
        : dirty.value
          ? t("studio.board.statusUnsaved")
          : t("studio.board.statusSaved"),
);

watch(
  () => [draft.value.title, draft.value.domain, status.value, statusKind.value, detail.value.current_version, lamps.value.length],
  () =>
    emit("info", {
      title: draft.value.title || "",
      domain: draft.value.domain || "",
      status: status.value,
      statusKind: statusKind.value,
      currentVersion: Number(detail.value.current_version || 0),
      lampCount: lamps.value.length,
    }),
  { immediate: true },
);

onBeforeRouteLeave(save);
onBeforeRouteUpdate(save);

function beforeUnload(e: BeforeUnloadEvent) {
  if (dirty.value) {
    e.preventDefault();
    e.returnValue = "";
  }
}

function onKeyDown(e: KeyboardEvent) {
  if (e.key === "Escape" && drawer.value && !bindingBusy.value) drawer.value = "";
}

onMounted(async () => {
  window.addEventListener("beforeunload", beforeUnload);
  window.addEventListener("keydown", onKeyDown);
  await refresh(true);
  if (!alive) return;
  poll = setInterval(refresh, 1600);
  try {
    const [personal, enterprise, templates] = await Promise.all([api.mySkills(), api.catalogSkills(), request<{templates: CatalogueItem[]}>("/api/work/templates")]);
    subTemplates.value = templates.templates;
    skills.value = [...new Map([...enterprise.skills, ...personal.skills].map(s => [s.name, s])).values()]
      .sort((a, b) => a.title.localeCompare(b.title));
    if (detail.value.manage_connectors) readonlySources.value = await request<Config[]>(base + "/readonly-sources");
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  }
});

onUnmounted(() => {
  alive = false;
  clearTimeout(toastTimer);
  clearInterval(poll);
  clearTimeout(debounce);
  clearTimeout(glow);
  window.removeEventListener("beforeunload", beforeUnload);
  window.removeEventListener("keydown", onKeyDown);
});

function setTitle(title: string) {
  draft.value.title = title;
}

function openMaterials() {
  if (!trial.value) drawer.value = "materials";
}

defineExpose({ setTitle, openMaterials, refresh });

function makeRoute() {
  const id = "route_" + crypto.randomUUID().slice(0, 8);
  draft.value.routes.push({ id, label: t("studio.board.newRouteLabel"), steps: [], confirm: [] });
  draft.value.goals[id] = t("studio.board.defaultGoal");
  routeId.value = id;
}

function removeCurrentRoute() {
  if (!route.value || draft.value.routes.length <= 1) return;
  const rid = route.value.id;
  draft.value.routes = draft.value.routes.filter((r: Config) => r.id !== rid);
  delete draft.value.goals[rid];
  if (draft.value.route_labels) delete draft.value.route_labels[rid];
  routeId.value = draft.value.routes[0]?.id || "";
}

function applyArchetype(name: "review" | "closed_loop") {
  if (name === "review") {
    draft.value.title = draft.value.title || t("studio.board.archReviewTitle");
    draft.value.trigger_hint = draft.value.trigger_hint || t("studio.board.archReviewTrigger");
    draft.value.slots = [
      { id: "materials", label: t("studio.board.archReviewMaterialsLabel"), kind: "delivery", description: t("studio.board.archReviewMaterialsDesc"), optional: true, expected_files: ["materials"] },
      { id: "conclusion", label: t("studio.board.archReviewConclusionLabel"), kind: "delivery", description: t("studio.board.archReviewConclusionDesc"), stoppable: true, expected_files: ["report.md"] },
    ];
    draft.value.routes = [{ id: "default", label: t("studio.board.archReviewRoute"), steps: ["materials", "conclusion"], confirm: ["conclusion"] }];
    draft.value.goals = { default: t("studio.board.archReviewGoalDefault"), conclusion: t("studio.board.archReviewGoalConclusion") };
    routeId.value = "default";
    note.value = t("studio.board.archReviewNote");
  } else {
    draft.value.title = draft.value.title || t("studio.board.archLoopTitle");
    draft.value.trigger_hint = draft.value.trigger_hint || t("studio.board.archLoopTrigger");
    draft.value.slots = [
      { id: "snapshot", label: t("studio.board.archLoopSnapshotLabel"), kind: "capture", expected_files: ["snapshot.json"], description: t("studio.board.archLoopSnapshotDesc") },
      { id: "evidence", label: t("studio.board.archLoopEvidenceLabel"), kind: "delivery", description: t("studio.board.archLoopEvidenceDesc"), optional: true, expected_files: ["materials"] },
      { id: "report", label: t("studio.board.archLoopReportLabel"), kind: "delivery", description: t("studio.board.archLoopReportDesc"), stoppable: true, expected_files: ["report.md"] },
      { id: "writeback", label: t("studio.board.archLoopWritebackLabel"), kind: "action", expected_files: ["receipt.json"], description: t("studio.board.archLoopWritebackDesc") },
    ];
    draft.value.routes = [{ id: "default", label: t("studio.board.archLoopRoute"), steps: ["snapshot", "evidence", "report", "writeback"], confirm: ["report"] }];
    draft.value.goals = { default: t("studio.board.archLoopGoalDefault"), report: t("studio.board.archLoopGoalReport") };
    routeId.value = "default";
    note.value = t("studio.board.archLoopNote");
  }
}

function openOpeningPreview() {
  const firstRoute = draft.value.routes?.[0]?.id || "";
  previewRouteId.value = route.value?.id || firstRoute;
  previewGoal.value = previewRouteId.value;
  previewScope.value = {};
  drawer.value = "opening_preview";
}

const previewRouteObj = computed(
  () => draft.value.routes?.find((r: Config) => r.id === previewRouteId.value) || draft.value.routes?.[0],
);
const previewSteps = computed<Config[]>(() => {
  const steps: string[] = previewRouteObj.value?.steps || [];
  const cut = previewGoal.value && previewGoal.value !== previewRouteObj.value?.id ? steps.indexOf(previewGoal.value) : -1;
  const activeIds = cut >= 0 ? steps.slice(0, cut + 1) : steps;
  return activeIds.map((id) => draft.value.slots.find((s: Config) => s.id === id)).filter(Boolean);
});
const previewStoppableChoices = computed<Config[]>(() => {
  const steps: string[] = previewRouteObj.value?.steps || [];
  return steps
    .map((id) => draft.value.slots.find((s: Config) => s.id === id))
    .filter((s: Config) => s && s.stoppable);
});

function fixIssue(issue: Config) {
  if (issue.connector_id && detail.value.manage_connectors) {
    void router.push({path:"/admin/connectors", query:{connector:issue.connector_id}});
    return;
  }
  if (issue.handler) {
    const ownerLamp = draft.value.slots.find((s: Config) => s.handler === issue.handler);
    if (ownerLamp) {
      selected.value = ownerLamp.id;
      forge();
      return;
    }
  }
  if (issue.code === "kind" || issue.code === "title" || issue.code === "routes") {
    openMeta();
    return;
  }
  drawer.value = "";
  emit("mention", t("studio.board.fixIssueMention", { message: issue.message }));
}

function openCredentialSlot(slot: string, env: "test" | "prod") {
  environment.value = env;
  slotName.value = slot;
  const handlers = draft.value.forged_handlers || {};
  const matchingHandler = Object.entries(handlers).find(
    ([, cfg]) => (cfg as Config)?.credential_slot === slot,
  )?.[0];
  const targetLamp =
    (matchingHandler && draft.value.slots.find((s: Config) => s.handler === matchingHandler)) ||
    draft.value.slots.find((s: Config) => ["capture", "action"].includes(s.kind));
  if (targetLamp) {
    selected.value = targetLamp.id;
    forge();
  }
}

function inspect(id: string) {
  skillSearch.value = "";
  selected.value = id;
  drawer.value = "lamp";
}

function add(kind: string, index: number) {
  if (!route.value) makeRoute();
  const id = "lamp_" + crypto.randomUUID().slice(0, 8);
  const actualKind = kind === "external" ? "capture" : kind;
  draft.value.slots.push({
    id,
    label:
      kind === "sub_order"
        ? t("work.sub.kind")
        : kind === "delivery"
        ? t("studio.board.newDeliveryStep")
        : kind === "external"
          ? t("studio.board.newExternalStep")
          : kind === "capture"
            ? t("studio.board.newCaptureStep")
            : t("studio.board.newActionStep"),
    kind: actualKind,
    description: "",
    expected_files: actualKind === "capture" ? ["snapshot.json"] : actualKind === "action" ? ["receipt.json"] : [],
  });
  route.value.steps.splice(index, 0, id);
  inspect(id);
  if (kind === "external") forge();
}

function move(from: string, to: string) {
  const steps: string[] = route.value.steps;
  const a = steps.indexOf(from);
  const b = steps.indexOf(to);
  if (a < 0 || b < 0 || a === b) return;
  steps.splice(a, 1);
  steps.splice(b, 0, from);
}

function remove() {
  const id = selected.value;
  if (lamp.value?.connector_tool) changeHandler("");
  draft.value.slots = draft.value.slots.filter((s: Config) => s.id !== id);
  for (const r of draft.value.routes) {
    r.steps = r.steps.filter((x: string) => x !== id);
    r.confirm = (r.confirm || []).filter((x: string) => x !== id);
  }
  delete draft.value.goals[id];
  if (draft.value.sources) delete draft.value.sources[id];
  drawer.value = "";
}

function setFilePart(index: number, key: 'name' | 'suffix', value: string) {
  const values = [...(lamp.value.expected_files || [])];
  const parts = fileParts(values[index] || '');
  parts[key] = value.trim();
  const suffix = parts.suffix ? '.' + parts.suffix.replace(/^\*?\./, '') : '';
  values[index] = parts.name ? parts.name + suffix : suffix ? '*' + suffix : '';
  lamp.value.expected_files = values;
}
const fileDeclarationsReady = computed(() => !!draft.value.slots?.length && draft.value.slots.every((s: Config) => s.kind === "sub_order" || validFiles(s.expected_files)));

function changeKind(kind: string) {
  const s = lamp.value;
  if (!s || s.kind === kind) return;
  s.kind = kind;
  delete s.tool;
  changeHandler("");
  if (kind === "sub_order") {
    s.expected_files = [];
    delete s.skill;
    delete s.confirm;
    s.sub_scope_map ||= {};
    for (const r of draft.value.routes) r.confirm = (r.confirm || []).filter((id: string) => id !== s.id);
  } else {
    delete s.sub_kind; delete s.sub_route; delete s.sub_scope_map;
  }
  if (!s.expected_files?.some((value: string) => value.trim())) s.expected_files = kind === "capture" ? ["snapshot.json"] : kind === "action" ? ["receipt.json"] : [];
}

function changeHandler(name: string) {
  const node = lamp.value;
  const previous = node.handler;
  const wasConnector = !!node.connector_tool;
  if (name) node.handler = name; else delete node.handler;
  delete node.connector_tool;
  delete node.input_bindings;
  if (wasConnector && previous !== name && !draft.value.slots.some((s: Config) => s.handler === previous)) {
    delete draft.value.forged_handlers?.[previous];
  }
}

function toggle(key: string) {
  const s = lamp.value;
  if (key === "confirm") {
    const steps = route.value.confirm || [];
    route.value.confirm = steps.includes(s.id) ? steps.filter((x: string) => x !== s.id) : [...steps, s.id];
    return;
  }
  s[key] = !s[key];
  if (key === "stoppable") {
    if (s[key]) draft.value.goals[s.id] = s.label;
    else delete draft.value.goals[s.id];
  }
}

function openMeta() {
  meta.value = JSON.stringify(
    { select: draft.value.select || [], starter_skills: draft.value.starter_skills || [] },
    null,
    2,
  );
  drawer.value = "meta";
}

async function undoEdit(reverse = false) {
  if (busy.value || !(await save())) return;
  busy.value = true;
  try {
    apply(
      await post(base + "/board", {
        operation: reverse ? "RedoLampBoard" : "UndoLampBoard",
        draft_no: detail.value.draft?.draft_no,
      }),
    );
    flash.value = [];
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value = false;
  }
}

async function rehearse(op = "open", step = "", delayed = false) {
  if (busy.value || !(await save())) return;
  busy.value = true;
  error.value = "";
  drawer.value = "";
  try {
    const before = trial.value;
    const data = await post<Order>(base + "/trial", {
      mode: "rehearsal",
      op,
      step,
      delayed,
      scope: { route: route.value.id },
      draft_no: detail.value.draft?.draft_no,
      order_id: before?.order_id,
      revision: before?.revision,
      token: before?.preview?.token,
      proposal: { summary: t("studio.board.trialProposalSummary") },
      data: { summary: t("studio.board.trialDataSummary") },
    });
    cascade.value = op === "redo" ? lamps.value.findIndex((s) => s.id === step) : -1;
    trial.value = data;
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value = false;
  }
}

function endTrial() {
  trial.value = undefined;
  cascade.value = -1;
  void refresh();
}

async function saveForgedTool(payload: { name: string; spec: Config; output?: string }) {
  const node = lamp.value;
  if (!node) return false;
  const same = node.connector_tool && node.connector_tool === payload.spec.connector_tool;
  const previous = node.handler;
  if (detail.value.manage_connectors) {
    draft.value.forged_handlers ||= {};
    draft.value.forged_handlers[payload.name] = payload.spec;
  }
  node.kind = payload.spec.kind;
  delete node.tool;
  delete node.skill;
  node.handler = payload.name;
  if (payload.spec.connector_tool) {
    node.connector_tool = payload.spec.connector_tool;
    node.input_bindings = payload.spec.input_bindings;
    if (payload.output && (!same || !node.expected_files?.length)) node.expected_files = [payload.output];
  } else {
    delete node.connector_tool;
    delete node.input_bindings;
  }
  if (previous && previous !== payload.name && !draft.value.slots.some((s: Config) => s.handler === previous)) {
    delete draft.value.forged_handlers?.[previous];
  }
  return save();
}

function forge() {
  drawer.value = "forge";
  note.value = error.value = "";
}

async function action(op: string) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  note.value = "";
  try {
    if (op === "meta") {
      Object.assign(draft.value, JSON.parse(meta.value));
      const starter = draft.value.starter_skill_draft?.name;
      if (starter) draft.value.starter_skills = [...new Set([...draft.value.starter_skills, starter])];
      if (await save()) drawer.value = "";
      return;
    }
    if (op === "credentials") {
      if (!slotName.value.trim()) throw new Error(t("studio.board.credSlotRequired"));
      const payload = credRaw.value.trim()
        ? JSON.parse(credRaw.value)
        : credKey.value.trim() && credValue.value
          ? { [credKey.value.trim()]: credValue.value }
          : null;
      if (!payload) throw new Error(t("studio.board.credFieldRequired"));
      await request("/api/work/credentials/" + environment.value + "/" + encodeURIComponent(slotName.value.trim()), {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      credValue.value = "";
      credRaw.value = "";
      note.value = t("studio.board.credSavedNote", {
        env: environment.value === "prod" ? t("studio.board.envProd") : t("studio.board.envTest"),
        slot: slotName.value,
      });
      return;
    }
    if (dirty.value && !(await save())) return;
    if (op === "verify") {
      drawer.value = "publish";
      audit.value = await post(base + "/verify");
    }
    if (op === "trial") {
      contractOrder.value = await post(base + "/trial", { scope: JSON.parse(trialScope.value) });
    }
    if (op === "publish") {
      const r = await post<Config>(base + "/publish", {
        confirmed: true,
        draft_no: detail.value.draft.draft_no,
      });
      await refresh(true);
      drawer.value = "";
      note.value = t("studio.board.publishedNote", { ref: r.ref });
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value = false;
  }
}

async function dropped(e: DragEvent) {
  try {
    await upload(await droppedFiles(e.dataTransfer));
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  }
}

async function upload(files: FileList | File[] | null) {
  if (!files?.length) return;
  try {
    const body = new FormData();
    for (const file of files) body.append("file", file, relativeName(file));
    const data = await request<{ materials: Config[] }>(base + "/import", { method: "POST", body });
    materials.value.push(...data.materials);
    emit("imported");
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  }
}

const drawerTitles = computed<Record<string, string>>(() => ({
  lamp: t("studio.board.drawerLamp"),
  meta: t("studio.board.drawerMeta"),
  opening_preview: t("studio.board.drawerOpeningPreview"),
  forge: t("studio.board.drawerForge"),
  materials: t("studio.board.drawerMaterials"),
  publish: t("studio.board.drawerPublish"),
}));

const switchOptions = computed<Record<string, string>>(() => ({
  ...(lamp.value?.kind === 'sub_order' ? {} : { confirm: t("studio.board.switchConfirm") }),
  optional: t("studio.board.switchOptional"),
  stoppable: t("studio.board.switchStoppable"),
}));
</script>

<template>
  <div class="design-board-root">
  <TemplateAccess v-if="accessOpen" :path="base + '/access'" :title="detail.title" @close="accessOpen=false" @saved="refresh(true)" />
  <section class="stage-pane" @dragover.prevent @drop.prevent="dropped($event)">
    <header class="stage-head">
      <div class="route-pills" :aria-label="t('studio.board.routesAria')">
        <button
          v-for="r in draft.routes"
          :key="r.id"
          type="button"
          class="route-pill"
          :class="{ active: route?.id === r.id }"
          :aria-pressed="route?.id === r.id"
          :disabled="!!trial || busy"
          @click="routeId = r.id"
        >
          {{ r.label === "\u9ed8\u8ba4\u8def\u7ebf" ? t("studio.common.defaultRoute") : r.label }}
        </button>
      </div>
      <div class="stage-head-right">
        <button v-if="!trial" class="btn ghost sm" type="button" :disabled="!detail.id" @click="openOpeningPreview">
          {{ t("studio.board.openingPreviewBtn") }}
        </button>
        <button v-if="!trial" class="btn sm" type="button" :disabled="!detail.id" @click="openMeta">
          {{ t("studio.board.settingsBtn") }}
        </button>
        <button class="btn ghost sm" type="button" @click="emit('resize')">
          {{ expanded ? t("studio.board.restoreCanvas") : t("studio.board.expandCanvas") }}
        </button>
      </div>
    </header>

    <p v-if="detail.pending_publication" class="notice" role="status">{{ t("studio.board.pendingPubNotice", { next: detail.current_version + 1, current: detail.current_version }) }}</p>
    <div v-if="saveToast" class="draft-toast" role="status">{{ t("studio.board.savedToast") }}</div>
    <div
      v-if="trial"
      class="trial-banner"
      :class="{ frozen: trial.frozen, done: trial.goal_met }"
      role="status"
    >
      <strong>{{ trial.frozen ? t("studio.board.trialFrozenTitle") : trial.goal_met ? t("studio.board.trialDoneTitle") : t("studio.board.trialActiveTitle") }}</strong>
      <span>{{
        trial.frozen
          ? t("studio.board.trialFrozenDesc")
          : trial.goal_met
            ? t("studio.board.trialDoneDesc")
            : t("studio.board.trialSimulating", { step: trial.steps.find((s) => s.state === "todo")?.label || "" })
      }}</span>
    </div>

    <div v-if="error && !drawer" class="notice error" role="alert">
      {{ error }}
      <button v-if="!trial" class="link-btn" type="button" @click="refresh(true)">{{ t("studio.board.reloadBtn") }}</button>
      <button v-if="dirty && !conflict" class="link-btn" type="button" @click="save">{{ t("studio.board.retrySaveBtn") }}</button>
      <button class="link-btn" type="button" :aria-label="t('studio.board.closeNoticeAria')" @click="error = ''">×</button>
    </div>
    <div v-if="note && !drawer" class="notice" role="status">
      {{ note }} <button class="link-btn" type="button" @click="note = ''">{{ t("studio.common.close") }}</button>
    </div>

    <LampCanvas
      :lamps="lamps"
      :route="route"
      :sources="draft.sources"
      :order="trial"
      :flash="flash"
      :busy="busy || !detail.id"
      :cascade="cascade"
      @inspect="inspect"
      @add="add"
      @move="move"
      @mention="emit('mention', $event)"
      @undo="undoEdit()"
      @perform="rehearse"
      @apply-archetype="applyArchetype"
      @open-materials="openMaterials"
    />

    <footer class="stage-foot">
      <div class="foot-pills">
        <button class="btn ghost sm" type="button" v-if="!trial" @click="drawer = 'materials'">
          {{ t("studio.board.materialsBtn", { count: materials.length }) }}
        </button>
        <button v-if="detail.can_undo && !trial" class="btn ghost sm" type="button" :disabled="busy" @click="undoEdit()">
          {{ t("studio.board.undoBtn") }}
        </button>
        <button
          v-if="detail.can_redo && !trial"
          class="btn ghost sm"
          type="button"
          :disabled="busy"
          @click="undoEdit(true)"
        >
          {{ t("studio.board.redoBtn") }}
        </button>
      </div>
      <div class="foot-actions">
        <button class="btn" type="button" :disabled="busy || !lamps.length" @click="trial ? endTrial() : rehearse()">
          {{ trial ? t("studio.board.exitPreviewBtn") : t("studio.board.previewBtn") }}
        </button>
        <button class="btn primary" type="button" :disabled="busy || !!trial || !detail.id || !fileDeclarationsReady" @click="action('verify')">
          {{ t("studio.board.publishBtn", { version: (detail.current_version || 0) + 1 }) }}
        </button>
      </div>
    </footer>

    <!-- Unified Right Slide-Out Drawer (Lamp Inspector) or Centered Modal (Settings / Forge / Materials / Publish) -->
    <div
      v-if="drawer"
      :class="drawer === 'lamp' ? 'drawer-mask' : 'modal-mask'"
      role="dialog"
      aria-modal="true"
      :aria-label="drawerTitles[drawer] || t('studio.board.drawerFallback')"
      @click.self="!bindingBusy && (drawer = '')"
    >
      <div :class="drawer === 'lamp' ? 'drawer-panel' : 'modal-panel modal-wide'">
        <header class="modal-head">
          <h3 class="modal-title">{{ drawerTitles[drawer] }}</h3>
          <button class="btn ghost icon-btn" type="button" :aria-label="t('studio.common.close')" :disabled="bindingBusy" @click="drawer = ''">✕</button>
        </header>

        <SealedToolModal v-if="drawer === 'forge' && lamp" :manage="detail.manage_connectors" :tid="tid" :lamp="lamp"
          :prior-slots="priorSlots" :opening-fields="draft.opening_fields || []" :persist="saveForgedTool"
          @busy="bindingBusy = $event" @tested="refresh(true)" @mention="drawer = ''; emit('mention', $event)" @close="drawer = 'lamp'"
          @finished="drawer = ''; note = $event" />
        <div v-else class="modal-body">
        <fieldset class="board-fieldset" :disabled="busy">
          <p v-if="error" class="error">{{ error }}</p>
          <p v-if="note" class="notice-bar">{{ note }}</p>

          <!-- 1. Lamp Inspector Drawer -->
          <template v-if="drawer === 'lamp' && lamp">
            <label class="field">{{ t("studio.board.stepNameLabel") }}<input v-model="lamp.label" :placeholder="t('studio.board.stepNamePlaceholder')" /></label>
            <label class="field">{{ t("studio.board.stepDescLabel") }}<textarea v-model="lamp.description" rows="3" :placeholder="t('studio.board.stepDescPlaceholder')" /></label>
            <div class="kind-grid" :aria-label="t('studio.board.stepKindAria')">
              <button type="button" class="kind-opt" :class="{active: lamp.kind === 'delivery'}" :aria-pressed="lamp.kind === 'delivery'" @click="changeKind('delivery')">{{ t("studio.board.kindDelivery") }}</button>
              <button type="button" class="kind-opt" :class="{active: ['capture', 'action'].includes(lamp.kind)}" :aria-pressed="['capture', 'action'].includes(lamp.kind)" @click="forge">{{ t("studio.board.kindExternal") }}</button>
              <button type="button" class="kind-opt" :class="{active: lamp.kind === 'sub_order'}" :aria-pressed="lamp.kind === 'sub_order'" @click="changeKind('sub_order')">▧ {{ t('work.sub.kind') }}</button>
            </div>
            <section v-if="lamp.kind === 'sub_order'" class="sub-template-fields">
              <p class="muted">{{ t('work.sub.contract') }}</p>
              <label class="field">{{ t('work.sub.target') }}
                <select :value="lamp.sub_kind || ''" @change="selectSubTemplate(($event.target as HTMLSelectElement).value)">
                  <option value="" disabled>{{ t('work.sub.selectTarget') }}</option>
                  <option v-if="lamp.sub_kind && !subTemplate" :value="lamp.sub_kind">{{ lamp.sub_kind }}</option>
                  <option v-for="item in subTemplates.filter(item => item.kind !== draft.kind)" :key="item.kind" :value="item.kind">{{ item.title }}</option>
                </select>
              </label>
              <label v-if="subTemplate" class="field">{{ t('work.sub.route') }}
                <select v-model="lamp.sub_route"><option :value="undefined">{{ t('work.sub.defaultRoute') }}</option><option v-for="(label, id) in subTemplate.route_labels" :key="id" :value="id">{{ label }}</option></select>
              </label>
              <template v-if="subTemplate?.opening_fields?.length">
                <strong>{{ t('work.sub.mapping') }}</strong><p class="muted">{{ t('work.sub.mappingHint') }}</p>
                <label v-for="field in subTemplate.opening_fields" :key="field.name" class="field">{{ field.label || field.name }}{{ field.required ? ' *' : '' }}
                  <select :value="lamp.sub_scope_map?.[field.name] || ''" @change="mapSubField(field.name, ($event.target as HTMLSelectElement).value)">
                    <option value="">{{ t('work.sub.unmapped') }}</option><option value="intent">{{ t('work.sub.intent') }}</option>
                    <option v-for="source in draft.opening_fields || []" :key="source.name" :value="source.name">{{ source.label || source.name }}</option>
                  </select>
                </label>
              </template>
              <p v-else-if="subTemplate" class="muted">{{ t('work.sub.noFields') }}</p>
            </section>
            <div class="switch-list">
              <button
                v-for="(label, k) in switchOptions"
                :key="k"
                type="button"
                class="switch-row"
                role="switch"
                :aria-label="label"
                :aria-describedby="k === 'confirm' && lamp.kind === 'delivery' ? 'delivery-confirm-hint' : undefined"
                :aria-checked="
                  k === 'confirm' ? lamp.kind === 'action' || !!route?.confirm?.includes(lamp.id) : !!lamp[k]
                "
                :disabled="k === 'confirm' && lamp.kind === 'action'"
                @click="toggle(k)"
              >
                <span class="switch-copy">
                  <strong>{{ label }}</strong>
                  <small v-if="k === 'confirm' && lamp.kind === 'delivery'" id="delivery-confirm-hint">
                    {{ t("studio.board.deliveryConfirmHint") }}
                  </small>
                </span>
                <i
                  class="switch"
                  :class="{
                    on:
                      k === 'confirm' ? lamp.kind === 'action' || route?.confirm?.includes(lamp.id) : lamp[k],
                  }"
                />
              </button>
            </div>
            <button v-if="['capture', 'action'].includes(lamp.kind)" class="btn soft" type="button" @click="forge">
              {{ t("studio.board.changeCapability", { name: capabilityName(lamp) }) }}
            </button>
            <section v-if="lamp.kind !== 'sub_order'" class="required-files" :class="{ invalid: !validFiles(lamp.expected_files) }">
              <strong>{{ t("studio.board.requiredFilesTitle") }} <span class="required-mark">*</span></strong>
              <p class="hint">{{ t("studio.board.requiredFilesHint") }}</p>
              <div v-for="(pattern, index) in (lamp.expected_files?.length ? lamp.expected_files : [''])" :key="index" class="file-declaration-row">
                <label class="field">{{ t("studio.board.fileNameLabel") }}<input :value="fileParts(pattern).name" :placeholder="t('studio.board.fileNamePlaceholder')" @input="setFilePart(Number(index), 'name', ($event.target as HTMLInputElement).value)" /></label>
                <label class="field">{{ t("studio.board.fileSuffixLabel") }}<input :value="fileParts(pattern).suffix" :placeholder="t('studio.board.fileSuffixPlaceholder')" @input="setFilePart(Number(index), 'suffix', ($event.target as HTMLInputElement).value)" /></label>
                <button v-if="lamp.expected_files?.length > 1 || pattern" type="button" class="btn ghost compact" :aria-label="t('studio.board.removeFileAria')" @click="lamp.expected_files = (lamp.expected_files || []).filter((_: string, i: number) => i !== Number(index))">×</button>
              </div>
              <button class="btn ghost compact" @click="lamp.expected_files = [...(lamp.expected_files?.length ? lamp.expected_files : ['']), '']">{{ t("studio.board.addFileBtn") }}</button>
              <p v-if="!validFiles(lamp.expected_files)" class="error">{{ t("studio.board.invalidFilesError") }}</p>
            </section>
            <div v-if="lamp.kind === 'delivery'" class="skill-choice">
              <label class="field">{{ t("studio.board.recommendedSkillLabel") }}
                <select v-model="lamp.skill"><option :value="undefined">{{ t("studio.board.skillNone") }}</option><option v-for="s in visibleSkills" :key="s.name" :value="s.name">{{ s.title }} · {{ s.name }}</option></select>
              </label>
              <input v-model="skillSearch" :aria-label="t('studio.board.filterSkillAria')" :placeholder="t('studio.board.filterSkillPlaceholder')" type="search" />
            </div>

            <div class="toolbar">
              <button
                class="btn sm"
                type="button"
                :disabled="lamps[0]?.id === lamp.id"
                @click="move(lamp.id, lamps[lamps.findIndex((s) => s.id === lamp.id) - 1].id)"
              >
                {{ t("studio.board.moveUp") }}
              </button>
              <button
                class="btn sm"
                type="button"
                :disabled="lamps.at(-1)?.id === lamp.id"
                @click="move(lamp.id, lamps[lamps.findIndex((s) => s.id === lamp.id) + 1].id)"
              >
                {{ t("studio.board.moveDown") }}
              </button>
              <button class="btn ghost danger sm" style="margin-left: auto" type="button" @click="remove">
                {{ t("studio.board.removeStep") }}
              </button>
            </div>
          </template>

          <!-- 2. Template Settings Modal -->
          <template v-if="drawer === 'meta'">
            <div class="form-grid-2">
              <label class="field">{{ t("studio.board.metaTitle") }}<input v-model="draft.title" /></label>
              <label class="field">{{ t("studio.board.metaKind") }}<input v-model="draft.kind" :placeholder="t('studio.board.metaKindPlaceholder')" /></label>
            </div>
            <div class="form-grid-2">
              <label v-if="detail.current_version" class="field">{{ t("studio.board.metaAccess") }}<button class="btn" type="button" @click="accessOpen=true">{{ t("studio.board.metaAccessBtn") }}</button></label>
              <label v-else class="field">{{ t("studio.board.metaTags") }}<input :value="(draft.tags || []).join(t('studio.common.commaSep'))" :placeholder="t('studio.board.metaTagsPlaceholder')" @change="draft.tags = ($event.target as HTMLInputElement).value.split(/[,，、]/).map(tag=>tag.trim()).filter(Boolean)" /></label>
              <label class="field">{{ t("studio.board.metaDomain") }}<input v-model="draft.domain" :placeholder="t('studio.board.metaDomainPlaceholder')" /></label>
              <label class="field">
                {{ t("studio.board.metaVisibility") }}
                <select v-model="draft.visibility">
                  <option value="enterprise_archive">{{ t("studio.board.visEnterprise") }}</option>
                  <option value="private">{{ t("studio.board.visPrivate") }}</option>
                </select>
              </label>
            </div>
            <label class="field">
              {{ t("studio.board.metaTrigger") }}
              <textarea v-model="draft.trigger_hint" rows="2" :placeholder="t('studio.board.metaTriggerPlaceholder')" />
            </label>

            <div class="meta-section">
              <div class="meta-section-head">
                <strong>{{ t("studio.board.routeSettingsTitle") }}</strong>
                <div class="toolbar">
                  <button
                    v-if="draft.routes.length > 1"
                    class="btn ghost danger sm"
                    type="button"
                    @click="removeCurrentRoute"
                  >
                    {{ t("studio.board.deleteRouteBtn") }}
                  </button>
                  <button class="btn soft sm" type="button" @click="makeRoute">{{ t("studio.board.addRouteBtn") }}</button>
                </div>
              </div>
              <div class="form-grid-2">
                <label v-if="route" class="field">
                  {{ t("studio.board.currentRouteLabel") }}
                  <input
                    v-model="route.label"
                    @input="(draft.route_labels ||= {})[route.id] = route.label"
                  />
                </label>
                <label class="field">
                  {{ t("studio.board.routeConditionLabel") }}
                  <select
                    :value="route?.available_when?.truthy || ''"
                    @change="
                      route &&
                      (route.available_when = ($event.target as HTMLSelectElement).value
                        ? { truthy: ($event.target as HTMLSelectElement).value }
                        : {})
                    "
                  >
                    <option value="">{{ t("studio.board.routeAlwaysAvailable") }}</option>
                    <option v-for="f in draft.opening_fields" :key="f.name" :value="f.name">
                      {{ t("studio.board.routeWhenTruthy", { field: f.label || f.name }) }}
                    </option>
                  </select>
                </label>
              </div>
            </div>

            <div class="meta-section">
              <div class="meta-section-head">
                <strong>{{ t("studio.board.openingFieldsTitle") }}</strong>
                <button
                  class="btn soft sm"
                  type="button"
                  :disabled="draft.opening_fields.length >= 3"
                  @click="
                    draft.opening_fields.push({
                      name: 'field_' + (draft.opening_fields.length + 1),
                      label: '',
                      type: 'text',
                    })
                  "
                >
                  {{ t("studio.board.addFieldBtn") }}
                </button>
              </div>
              <p v-if="!draft.opening_fields.length" class="muted" style="font-size: 12.5px; margin: 0">
                {{ t("studio.board.noOpeningFields") }}
              </p>
              <div v-for="(f, i) in draft.opening_fields" :key="i" class="opening-field-block">
                <div class="opening-field-row">
                  <input v-model="f.name" :placeholder="t('studio.board.fieldKeyPlaceholder')" :aria-label="t('studio.board.fieldKeyAria')" />
                  <input v-model="f.label" :placeholder="t('studio.board.fieldLabelPlaceholder')" :aria-label="t('studio.board.fieldLabelPlaceholder')" />
                  <select v-model="f.type" :aria-label="t('studio.board.fieldTypeAria')">
                    <option value="text">{{ t("studio.board.fieldTypeText") }}</option>
                    <option value="boolean">{{ t("studio.board.fieldTypeBoolean") }}</option>
                    <option value="select">{{ t("studio.board.fieldTypeSelect") }}</option>
                  </select>
                  <label class="check-row" style="font-size: 12px; white-space: nowrap">
                    <input v-model="f.required" type="checkbox" />
                    <span>{{ t("studio.board.fieldRequired") }}</span>
                  </label>
                  <button class="btn ghost danger sm" type="button" @click="draft.opening_fields.splice(i, 1)">
                    {{ t("studio.common.remove") }}
                  </button>
                </div>
                <input
                  v-if="f.type === 'select'"
                  :value="(f.options || []).join(', ')"
                  :placeholder="t('studio.board.fieldOptionsPlaceholder')"
                  style="margin-top: 6px; width: 100%"
                  @change="
                    f.options = ($event.target as HTMLInputElement).value
                      .split(/[,，]/)
                      .map((x) => x.trim())
                      .filter(Boolean)
                  "
                />
              </div>
            </div>

            <div v-if="readonlySources.length" class="meta-section">
              <strong>{{ t("studio.board.readonlyToolsTitle") }}</strong>
              <div class="check-grid">
                <label v-for="s in readonlySources" :key="s.service + ':' + s.name" class="check-row">
                  <input
                    v-model="draft.readonly_tools"
                    type="checkbox"
                    :value="'mcp__' + s.service + '__' + s.name"
                  />
                  <span>{{ s.service }} · {{ s.name }}</span>
                </label>
              </div>
            </div>

            <div class="meta-section">
              <strong>{{ t("studio.board.starterSkillTitle") }}</strong>
              <label class="field">
                {{ t("studio.board.starterSkillName") }}
                <input
                  v-model="draft.starter_skill_draft.name"
                  :placeholder="t('studio.board.starterSkillNamePlaceholder')"
                  @change="
                    draft.starter_skill_draft.name &&
                    (draft.starter_skills = [
                      ...new Set([...draft.starter_skills, draft.starter_skill_draft.name]),
                    ])
                  "
                />
              </label>
              <label class="field">
                {{ t("studio.board.starterSkillBody") }}
                <textarea v-model="draft.starter_skill_draft.body" rows="4" :placeholder="t('studio.board.starterSkillBodyPlaceholder')" />
              </label>
            </div>

            <details class="adv-details">
              <summary>{{ t("studio.board.advancedSummary") }}</summary>
              <label class="field" style="margin-top: 8px">
                {{ t("studio.board.advancedJsonLabel") }}
                <textarea v-model="meta" rows="7" />
              </label>
              <button class="btn sm" type="button" style="margin-top: 8px" @click="action('meta')">
                {{ t("studio.board.applyAdvancedBtn") }}
              </button>
            </details>
          </template>

          <!-- 2b. Live Opening Card Preview Modal -->
          <template v-if="drawer === 'opening_preview'">
            <p class="hint" style="margin: 0">
              {{ t("studio.board.openingPreviewHint") }}
            </p>
            <div class="meta-section">
              <div class="meta-section-head">
                <strong>{{ !draft.title || draft.title === "\u672a\u547d\u540d\u6a21\u677f" ? t("studio.common.untitledWorkOrderTemplate") : draft.title }}</strong>
                <span class="tag">{{ domainText(draft.domain) }}</span>
              </div>
              <p class="muted" style="margin: 4px 0 8px; font-size: 12.5px">
                {{ t("studio.board.openingPreviewTrigger", { text: draft.trigger_hint || t("studio.board.openingPreviewTriggerEmpty") }) }}
              </p>
              <label class="field">
                {{ t("studio.board.openingPreviewIntentLabel") }}
                <input disabled :value="t('studio.board.openingPreviewIntentExample', { title: draft.title || t('studio.board.openingPreviewThisTemplate') })" />
              </label>
              <div class="opening-fields-grid"><template v-for="f in draft.opening_fields" :key="f.name">
                <label v-if="['boolean', 'switch', 'bool'].includes(f.type)" class="check-row" style="margin-top: 6px">
                  <input v-model="previewScope[f.name]" type="checkbox" />
                  <span>{{ f.label || f.name }}<em v-if="f.required" style="color: var(--danger)"> *</em></span>
                </label>
                <label v-else class="field" style="margin-top: 6px">
                  <span>{{ f.label || f.name }}<em v-if="f.required" class="required-mark"> *</em></span>
                  <select v-if="f.options?.length" v-model="previewScope[f.name]">
                    <option v-for="o in f.options" :key="o" :value="o">{{ o }}</option>
                  </select>
                  <input v-else v-model="previewScope[f.name]" :placeholder="t('studio.board.openingPreviewInputPlaceholder', { field: f.label || f.name })" />
                </label>
              </template></div>
              <div class="form-grid-2" style="margin-top: 10px">
                <label class="field">
                  {{ t("studio.board.openingPreviewRouteLabel") }}
                  <select
                    v-model="previewRouteId"
                    @change="previewGoal = previewRouteId"
                  >
                    <option v-for="r in draft.routes" :key="r.id" :value="r.id">{{ r.label === "\u9ed8\u8ba4\u8def\u7ebf" ? t("studio.common.defaultRoute") : (r.label || r.id) }}</option>
                  </select>
                </label>
                <label class="field">
                  {{ t("studio.board.openingPreviewGoalLabel") }}
                  <select v-model="previewGoal">
                    <option :value="previewRouteObj?.id">{{ t("studio.board.openingPreviewFullRoute") }}</option>
                    <option v-for="s in previewStoppableChoices" :key="s.id" :value="s.id">
                      {{ t("studio.board.openingPreviewStopAt", { step: s.label }) }}
                    </option>
                  </select>
                </label>
              </div>
              <div class="mini-rail-box design-rail-box" style="margin-top: 10px">
                <div v-if="previewSteps.length" class="mini-rail">
                  <template v-for="(step, idx) in previewSteps" :key="step.id">
                    <span v-if="idx > 0" class="mini-wire" />
                    <div class="mini-node design-node" :class="'kind-' + (step.kind || 'delivery')">
                      <span class="mini-bead">{{ idx + 1 }}</span>
                      <span class="mini-label">{{ step.label || step.id }}</span>
                    </div>
                  </template>
                </div>
                <span v-else class="muted" style="font-size: 12px">{{ t("studio.board.openingPreviewNoSteps") }}</span>
              </div>
            </div>
          </template>

          <!-- 3. Materials Modal -->
          <template v-if="drawer === 'materials'">
            <p class="hint" style="margin: 0">
              {{ t("studio.board.materialsHint") }}
            </p>
            <div class="form-grid-2">
              <label class="btn file-choice">{{ t("studio.board.chooseFilesBtn") }}
                <input type="file" multiple @change="upload(($event.target as HTMLInputElement).files)" />
              </label>
              <label class="btn file-choice">{{ t("studio.board.chooseFolderBtn") }}
                <input type="file" webkitdirectory multiple @change="upload(($event.target as HTMLInputElement).files)" />
              </label>
            </div>
            <div v-if="!materials.length" class="muted" style="font-size: 13px">
              {{ t("studio.board.noMaterials") }}
            </div>
            <ul v-else class="material-list">
              <li v-for="m in materials" :key="m.sha256">
                <span>📄 {{ m.filename }}</span>
                <code class="muted">{{ m.sha256.slice(0, 8) }}</code>
              </li>
            </ul>
          </template>

          <!-- 5. Publish Audit Modal -->
          <template v-if="drawer === 'publish'">
            <div class="publish-summary" :class="{ ok: audit?.ok && detail.ready }">
              <strong>{{ audit?.ok && detail.ready ? t("studio.board.publishReadyTitle") : t("studio.board.publishBlockedTitle") }}</strong>
              <p class="muted" style="margin: 4px 0 0; font-size: 12.5px">
                {{ t("studio.board.publishSummaryDesc", { version: (detail.current_version || 0) + 1 }) }}
              </p>
            </div>

            <ul v-if="!detail.ready || !audit?.ok" class="issue-list">
              <li
                v-for="(issue, idx) in [...(detail.issues || []), ...(audit?.issues || [])].filter(
                  (item, pos, arr) => arr.findIndex((x) => x.message === item.message) === pos,
                )"
                :key="idx"
                class="issue-action-row"
              >
                <span>{{ issue.message }}</span>
                <button type="button" class="btn ghost compact" @click="fixIssue(issue)">
                  {{ issue.handler || ["kind", "title", "routes"].includes(issue.code) ? t("studio.board.fixNowBtn") : t("studio.board.askAssistantFixBtn") }}
                </button>
              </li>
            </ul>

            <section v-if="subWarnings.length" class="meta-section" role="status"><strong>{{ t('work.sub.warning') }}</strong><ul><li v-for="issue in subWarnings" :key="issue.message">{{ issue.message }}</li></ul></section>
            <div v-if="audit?.prod_issues?.length" class="meta-section"><strong>{{ t("studio.board.prodIssuesTitle") }}</strong><p v-for="issue in audit.prod_issues" :key="issue.message">{{ issue.message }} <button class="btn ghost compact" @click="fixIssue(issue)">{{ t("studio.board.fixNowBtn") }}</button></p></div>
            <div v-if="audit?.handlers && Object.keys(audit.handlers).length" class="meta-section">
              <strong>{{ t("studio.board.handlersAuditTitle") }}</strong>
              <ul class="material-list">
                <li v-for="(h, name) in audit.handlers" :key="name">
                  <span>{{ auditLabel(String(name)) }}</span>
                  <span class="pill" :class="h.tested ? 'published' : 'disabled'">
                    {{ h.tested ? t("studio.board.handlerTested") : t("studio.board.handlerUntested") }}
                  </span>
                </li>
              </ul>
            </div>

            <div v-if="audit?.credential_slots && Object.keys(audit.credential_slots).length" class="meta-section">
              <strong>{{ t("studio.board.credSlotsTitle") }}</strong>
              <ul class="material-list">
                <li v-for="(slotState, name) in audit.credential_slots" :key="name">
                  <code>{{ name }}</code>
                  <div class="toolbar">
                    <span class="pill" :class="slotState.test ? 'published' : 'disabled'">
                      {{ slotState.test ? t("studio.board.credTestReady") : t("studio.board.credTestMissing") }}
                    </span>
                    <span class="pill" :class="slotState.prod ? 'published' : 'disabled'">
                      {{ slotState.prod ? t("studio.board.credProdReady") : t("studio.board.credProdMissing") }}
                    </span>
                    <button
                      v-if="!slotState.prod || !slotState.test"
                      type="button"
                      class="btn ghost compact"
                      @click="openCredentialSlot(String(name), slotState.test ? 'prod' : 'test')"
                    >
                      {{ t("studio.board.configureBtn") }}
                    </button>
                  </div>
                </li>
              </ul>
            </div>

            <details v-if="detail.manage_connectors" class="adv-details">
              <summary>{{ t("studio.board.contractTrialSummary") }}</summary>
              <label class="field" style="margin-top: 8px">
                {{ t("studio.board.contractScopeLabel") }}
                <textarea v-model="trialScope" rows="2" />
              </label>
              <button class="btn soft sm" type="button" style="margin-top: 8px" @click="action('trial')">
                {{ t("studio.board.startContractTrialBtn") }}
              </button>
              <div v-if="contractOrder" style="margin-top: 10px; max-height: 360px; overflow: auto">
                <LampTrack
                  :order="contractOrder"
                  :trial="base + '/trial'"
                  @result="contractOrder = $event"
                />
              </div>
            </details>

          </template>
        </fieldset>
        </div>
        <footer v-if="drawer === 'meta'" class="modal-foot">
          <small class="muted meta-save" role="status">{{ error || status }}</small>
          <button class="btn primary" type="button" :disabled="busy || saving" @click="finishSettings">{{ t("studio.common.done") }}</button>
        </footer>
        <footer v-if="drawer === 'opening_preview'" class="modal-foot">
              <button class="btn ghost" type="button" @click="openMeta">{{ t("studio.board.editOpeningFieldsBtn") }}</button>
              <button class="btn primary" type="button" @click="drawer = ''">{{ t("studio.board.gotItBtn") }}</button>
        </footer>
        <footer v-if="drawer === 'publish'" class="modal-foot">
              <button class="btn ghost" type="button" @click="drawer = ''">{{ t("studio.common.cancel") }}</button>
              <button
                class="btn primary"
                type="button"
                :disabled="!fileDeclarationsReady || !detail.ready || !audit?.ok"
                @click="action('publish')"
              >
                {{ t("studio.board.confirmPublishBtn", { version: (detail.current_version || 0) + 1 }) }}
              </button>
        </footer>


        <footer v-if="drawer === 'lamp' && lamp" class="drawer-foot">
          <small class="muted" role="status">{{ error || note || status }}</small>
          <button
            class="btn soft sm"
            type="button"
            @click="
              drawer = '';
              emit('mention', t('studio.board.mentionStep', { label: lamp.label, id: lamp.id }));
            "
          >
            {{ t("studio.board.mentionAdjustBtn") }}
          </button>
        </footer>
      </div>
    </div>
  </section>
  </div>
</template>

<style scoped src="./studio-board.css"></style>
