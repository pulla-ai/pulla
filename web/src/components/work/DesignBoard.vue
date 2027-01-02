<script setup lang="ts">
import { ANY_FILE, isAnyFile, validFiles } from "../../utils/fileContract";
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter, onBeforeRouteLeave, onBeforeRouteUpdate } from "vue-router";
import { api, request } from "../../api";
import { templateTags } from "../../directory";
import { droppedFiles, relativeName } from "../../droppedFiles";
import { t } from "../../i18n";
import OpeningCard from "./OpeningCard.vue";
import { post, type Order, type CatalogueItem } from "../../workApi";
import TemplateAccess from "../TemplateAccess.vue";
import LampCanvas from "./LampCanvas.vue";
import VersionChanges from "./VersionChanges.vue";
import LampTrack from "./LampTrack.vue";
import SealedToolModal from "./SealedToolModal.vue";
import NavIcon from "../NavIcon.vue";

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
const editingCapIndex = ref<number | null>(null);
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
const routeLabelMap = computed<Record<string, string>>(() =>
  Object.fromEntries((draft.value.routes || []).map((r: Config) => [String(r.id || ""), String(r.label || "")])),
);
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
function lampCapabilities(slot?: Config): Config[] {
  if (!slot) return [];
  if (Array.isArray(slot.capabilities) && slot.capabilities.length) return slot.capabilities;
  if (slot.handler || slot.connector_tool) {
    return [{
      handler: slot.handler || "",
      kind: slot.kind === "action" ? "action" : "capture",
      connector_tool: slot.connector_tool || "",
      input_bindings: slot.input_bindings,
    }];
  }
  return [];
}
function capabilityEntryName(cap?: Config) {
  if (!cap) return "";
  const ref = cap.connector_tool;
  const resolved = [audit.value?.connector_names?.[ref], audit.value?.capability_titles?.[ref] || cap.title].filter(Boolean).join(" · ");
  if (resolved) return resolved;
  if (ref) return ref;
  return cap.handler || (cap.kind === "action" ? t("studio.board.capAction") : t("studio.board.capCapture"));
}
function auditLabel(name: string) {
  const steps = draft.value.slots.filter((s: Config) => lampCapabilities(s).some(c => c.handler === name));
  const cap = lampCapabilities(steps[0]).find(c => c.handler === name);
  return [...steps.map((s: Config) => s.label), capabilityEntryName(cap)].filter(Boolean).join(" · ") || t("studio.board.capExternal");
}
const editingCap = computed<Config | null>(() => {
  if (!lamp.value || editingCapIndex.value === null) return null;
  return lampCapabilities(lamp.value)[editingCapIndex.value] || null;
});

const previewDraft = ref<{ template: CatalogueItem; url: string; revision: number }>();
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

let refreshing = false;
let refreshGeneration = 0;
let lastFullRefresh = 0;
// A refresh requested by testing or uploading may finish while the designer is typing.
async function refresh(force = false, discard = false) {
  const atStart = revision;
  const expected = detail.value.draft?.draft_no;
  if (!force && (refreshing || busy.value || saving.value || trial.value)) return;
  const generation = ++refreshGeneration;
  refreshing = true;
  try {
    // Changes outside the template DB (credentials, service health) still get
    // a periodic full recheck. Publication always performs a fresh audit.
    const token = force || Date.now() - lastFullRefresh > 60000 ? '' : detail.value.sync_token || '';
    const data = await request<Config>(`${base}?since=${encodeURIComponent(token)}`);
    if (
      data.unchanged || generation !== refreshGeneration || !alive ||
      expected !== detail.value.draft?.draft_no ||
      saving.value ||
      (!force && (busy.value || trial.value))
    ) {
      return;
    }
    lastFullRefresh = Date.now();
    if (force && (!dirty.value || (discard && revision === atStart))) {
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
    } else if (!dirty.value) {
      detail.value = data;
      audit.value = data.audit;
    }
  } catch (e) {
    if (alive && generation === refreshGeneration) error.value = e instanceof Error ? e.message : String(e);
  } finally {
    if (generation === refreshGeneration) refreshing = false;
  }
}

function keepLocalCopy() {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([JSON.stringify(draft.value, null, 2)], { type: "application/json" }));
  link.download = (draft.value.title || "Pulla") + ".json";
  link.click();
  URL.revokeObjectURL(link.href);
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
      error.value = "";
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

const metaTags = ref("");
const invalidTags = computed(() => !detail.value?.current_version && !templateTags(metaTags.value));
watch(drawer, (name) => {
  if (name === "meta") metaTags.value = (draft.value.tags || []).join(t("studio.common.commaSep"));
});
function onMetaTagsChange() {
  const raw = metaTags.value;
  const tags = templateTags(raw);
  if (tags) draft.value.tags = tags;
}
async function finishSettings() {
  if (invalidTags.value) return;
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

function onVisibilityChange() {
  if (!document.hidden && alive) { lastFullRefresh = 0; void refresh(); }
}

onMounted(async () => {
  window.addEventListener("beforeunload", beforeUnload);
  window.addEventListener("keydown", onKeyDown);
  document.addEventListener("visibilitychange", onVisibilityChange);
  await refresh(true);
  if (!alive) return;
  poll = setInterval(() => {
    if (!document.hidden) void refresh();
  }, 1600);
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
  document.removeEventListener("visibilitychange", onVisibilityChange);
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
      { id: "materials", label: t("studio.board.archReviewMaterialsLabel"), kind: "delivery", description: t("studio.board.archReviewMaterialsDesc"), optional: true, expected_files: [ANY_FILE] },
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
      { id: "evidence", label: t("studio.board.archLoopEvidenceLabel"), kind: "delivery", description: t("studio.board.archLoopEvidenceDesc"), optional: true, expected_files: [ANY_FILE] },
      { id: "report", label: t("studio.board.archLoopReportLabel"), kind: "delivery", description: t("studio.board.archLoopReportDesc"), stoppable: true, expected_files: ["report.md"] },
      { id: "writeback", label: t("studio.board.archLoopWritebackLabel"), kind: "action", expected_files: ["receipt.json"], description: t("studio.board.archLoopWritebackDesc") },
    ];
    draft.value.routes = [{ id: "default", label: t("studio.board.archLoopRoute"), steps: ["snapshot", "evidence", "report", "writeback"], confirm: ["report"] }];
    draft.value.goals = { default: t("studio.board.archLoopGoalDefault"), report: t("studio.board.archLoopGoalReport") };
    routeId.value = "default";
    note.value = t("studio.board.archLoopNote");
  }
}

async function openOpeningPreview() {
  if (!(await save())) return;
  const { body, draft_no } = detail.value.draft;
  previewDraft.value = {
    template: { ...body, opening_fields: body.opening_fields || [] },
    revision: draft_no,
    url: base + "/opening-options",
  };
  drawer.value = "opening_preview";
}

function fixIssue(issue: Config) {
  if (issue.connector_id && detail.value.manage_connectors) {
    void router.push({path:"/admin/connectors", query:{connector:issue.connector_id}});
    return;
  }
  if (issue.handler) {
    const ownerLamp = draft.value.slots.find((s: Config) => lampCapabilities(s).some(c => c.handler === issue.handler));
    if (ownerLamp) {
      selected.value = ownerLamp.id;
      forge(lampCapabilities(ownerLamp).findIndex(c => c.handler === issue.handler));
      return;
    }
  }
  if (issue.code === "kind" || issue.code === "title" || issue.code === "routes") {
    openMeta();
    return;
  }
  const node = draft.value.slots.find((s: Config) => s.id === issue.step || issue.message?.includes(s.label));
  if (node) {
    selected.value = node.id;
    drawer.value = "lamp";
  } else openMeta();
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

const sharing = computed(() => draft.value.routes.filter((r: Config) => r.steps.includes(selected.value))
  .map((r: Config) => r.label || r.id));
const references = ref<string[]>([]);
function remove() {
  const id = selected.value;
  const tokens = [lamp.value?.label, id, ...(lamp.value?.expected_files || [])].filter(Boolean);
  const mentions = (s: string) => tokens.some(term => s.includes(term));
  references.value = draft.value.slots.filter((s: Config) => s.id !== id &&
    [s.description, s.prompt, JSON.stringify(s.capabilities)].some(t => t && mentions(t))).map((s: Config) => s.label);
  if (mentions(draft.value.trigger_hint || "")) references.value.push(draft.value.title);
  for (const [name, label] of Object.entries(draft.value.goals || {}))
    if (name !== id && typeof label === "string" && mentions(label)) references.value.push(label);
  for (const r of draft.value.routes)
    if (mentions(r.label || "") || (r.when && mentions(JSON.stringify(r.when)))) references.value.push(r.label || r.id);
  if (lamp.value) changeHandler("");
  draft.value.slots = draft.value.slots.filter((s: Config) => s.id !== id);
  for (const r of draft.value.routes) {
    r.steps = r.steps.filter((x: string) => x !== id);
    r.confirm = (r.confirm || []).filter((x: string) => x !== id);
  }
  delete draft.value.goals[id];
  if (draft.value.sources) delete draft.value.sources[id];
  drawer.value = "";
}

function setDeclaration(index: number, value: string) {
  const values = [...(lamp.value.expected_files || [])];
  values[index] = value;
  lamp.value.expected_files = values;
}
function editFileOption(index: number, option: number, value?: string) {
  const choices = (lamp.value.expected_files?.[index] || "").split("|");
  if (value === undefined) choices.splice(option, 1);
  else choices[option] = value;
  if (choices.length) setDeclaration(index, choices.join("|"));
  else lamp.value.expected_files = lamp.value.expected_files.filter((_: string, i: number) => i !== index);
}
const fileMode = computed<"any" | "ext" | "named">(() => {
  const list = lamp.value?.expected_files || [];
  if (list.length === 1 && isAnyFile(list[0])) return "any";
  if (list.length && list.every((p: string) => p.split("|").every((part: string) => {
    const v = part.trim();
    return v.startsWith("*.") || v.startsWith(".");
  }))) return "ext";
  return "named";
});
function setFileMode(mode: "any" | "ext" | "named") {
  if (!lamp.value) return;
  if (mode === "any") {
    lamp.value.expected_files = [ANY_FILE];
    return;
  }
  const list = (lamp.value.expected_files || []).filter((p: string) => !isAnyFile(p) && p.trim());
  if (mode === "ext") {
    const extList = list.filter((p: string) => p.split("|").every((part: string) => {
      const v = part.trim();
      return v.startsWith("*.") || v.startsWith(".");
    }));
    lamp.value.expected_files = extList.length ? extList : ["*.pdf"];
    return;
  }
  lamp.value.expected_files = list.length && fileMode.value !== "ext" ? list : ["report.md"];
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
  const oldHandlers = new Set(
    [node.handler, ...lampCapabilities(node).map((c: Config) => c.handler)].filter(Boolean),
  );
  if (name) node.handler = name; else delete node.handler;
  delete node.connector_tool;
  delete node.input_bindings;
  delete node.capabilities;
  for (const previous of oldHandlers) {
    if (previous !== name && !draft.value.slots.some((s: Config) => s.id !== node.id && (s.handler === previous || lampCapabilities(s).some((c: Config) => c.handler === previous)))) {
      delete draft.value.forged_handlers?.[previous];
    }
  }
}

function syncNodeCapabilities(node: Config, caps: Config[]) {
  const clean = caps.filter((c) => c && (c.handler || c.connector_tool));
  if (!clean.length) {
    delete node.capabilities;
    delete node.handler;
    delete node.connector_tool;
    delete node.input_bindings;
    return;
  }
  const hasAction = clean.some((c) => c.kind === "action");
  node.kind = hasAction ? "action" : "capture";
  const primary = clean.find((c) => c.kind === node.kind) || clean[0];
  node.capabilities = clean;
  if (primary.handler) node.handler = primary.handler;
  else delete node.handler;
  if (primary.connector_tool) node.connector_tool = primary.connector_tool;
  else delete node.connector_tool;
  if (primary.input_bindings) node.input_bindings = primary.input_bindings;
  else delete node.input_bindings;
}

function removeCapability(index: number) {
  const node = lamp.value;
  if (!node) return;
  const caps = [...lampCapabilities(node)];
  const [removed] = caps.splice(index, 1);
  editingCapIndex.value = null;
  note.value = error.value = "";
  syncNodeCapabilities(node, caps);
  if (!caps.length) node.kind = "delivery";
  const prevHandler = removed?.handler;
  if (
    prevHandler &&
    !draft.value.slots.some((s: Config) => s.handler === prevHandler || lampCapabilities(s).some((c: Config) => c.handler === prevHandler))
  ) {
    delete draft.value.forged_handlers?.[prevHandler];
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

async function rehearse(op = "open", step = "", delayed = false, handler?: string, selection?: import("../../workApi").ReceiptSelection) {
  if (busy.value || !(await save())) return;
  busy.value = true;
  error.value = "";
  drawer.value = "";
  try {
    const before = trial.value;
    const data = await post<Order>(base + "/trial", {
      mode: "rehearsal",
      handler,
      keep_open: (before?.steps.find(s => s.id === step)?.capabilities?.length || 0) > 1,
      op,
      step,
      delayed,
      ...selection,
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

async function saveForgedTool(payload: { name: string; spec: Config; output?: string; title?: string }) {
  const node = lamp.value;
  if (!node) return false;
  const existing = lampCapabilities(node).map((c) => ({ ...c }));
  const editIdx = editingCapIndex.value;
  const targetIdx =
    editIdx !== null && editIdx >= 0 && editIdx < existing.length
      ? editIdx
      : existing.findIndex(c => payload.spec.connector_tool && c.connector_tool === payload.spec.connector_tool);
  const previous = targetIdx >= 0 ? existing[targetIdx]?.handler : undefined;
  let handlerName = previous || payload.name;
  if (targetIdx < 0 && (existing.some(c => c.handler === handlerName) || draft.value.forged_handlers?.[handlerName])) {
    const short = String(payload.spec.connector_tool || "cap").split(".").pop() || "cap";
    handlerName = `connector.${node.id}.${short}`;
    let seq = 2;
    while (existing.some((c) => c.handler === handlerName) || draft.value.forged_handlers?.[handlerName]) {
      handlerName = `connector.${node.id}.${short}_${seq++}`;
    }
  }
  if (detail.value.manage_connectors) {
    draft.value.forged_handlers ||= {};
    draft.value.forged_handlers[handlerName] = payload.spec;
  }
  delete node.tool;
  const entry: Config = {
    handler: handlerName,
    kind: payload.spec.kind,
    ...(payload.spec.connector_tool ? { connector_tool: payload.spec.connector_tool, input_bindings: payload.spec.input_bindings } : {}),
    ...(payload.title ? { title: payload.title } : {}),
  };
  if (targetIdx >= 0) {
    existing[targetIdx] = entry;
  } else {
    existing.push(entry);
  }
  syncNodeCapabilities(node, existing);
  if (payload.spec.connector_tool && payload.output && !node.expected_files?.length) {
    node.expected_files = [payload.output];
  }
  editingCapIndex.value = null;
  return await save() ? handlerName : false;
}

function forge(index: number | null = null) {
  editingCapIndex.value = typeof index === "number" ? index : null;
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
  <div v-if="references.length" class="notice-bar" role="status">
    {{ t("work.stage.checkRefs", { items: references.join(" / ") }) }}
    <button class="btn ghost compact" type="button" @click="references = []">{{ t("drawer.close") }}</button>
  </div>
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

    <VersionChanges v-if="detail.draft_diff && !trial && !dirty" :diff="detail.draft_diff" :version="detail.current_version" :route-labels="routeLabelMap" />
    <p v-if="detail.pending_publication" class="notice" role="status">{{ t("studio.board.pendingPubNotice", { next: detail.current_version + 1, current: detail.current_version }) }}</p>
    <div v-if="saveToast" class="draft-toast" role="status">{{ t("studio.board.savedToast") }}</div>
    <div
      v-if="trial"
      class="trial-banner"
      :class="{ frozen: trial.frozen, done: trial.goal_met }"
      role="status"
    >
      <span>{{ t("studio.canvas.simulationOnly") }}</span>
      <strong>{{ trial.frozen ? t("studio.board.trialFrozenTitle") : trial.goal_met ? t("studio.board.trialDoneTitle") : t("studio.board.trialActiveTitle") }}</strong>
      <span>{{
        trial.frozen
          ? t("studio.board.trialFrozenDesc")
          : trial.goal_met
            ? t("studio.board.trialDoneDesc")
            : t("studio.board.trialSimulating", { step: trial.steps.find((s) => s.state === "todo")?.label || "" })
      }}</span>
    </div>

    <div v-if="(error || conflict) && !drawer" class="notice error" role="alert">
      {{ error || t("studio.board.conflictError") }}
      <button v-if="dirty" class="link-btn" type="button" @click="keepLocalCopy">{{ t("studio.board.keepLocalCopy") }}</button>
      <button v-if="!trial" class="link-btn" type="button" @click="refresh(true, true)">{{ t(dirty ? "studio.board.discardReload" : "studio.board.reloadBtn") }}</button>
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
          <button class="btn ghost icon-btn" type="button" :aria-label="t('studio.common.close')" :disabled="bindingBusy" @click="drawer = ''"><NavIcon name="close" :size="15" /></button>
        </header>

        <SealedToolModal v-if="drawer === 'forge' && lamp" :manage="detail.manage_connectors" :tid="tid" :lamp="lamp" :editing-cap="editingCap"
          :prior-slots="priorSlots" :opening-fields="draft.opening_fields || []" :persist="saveForgedTool"
          @busy="bindingBusy = $event" @tested="refresh(true)" @mention="drawer = ''; emit('mention', $event)" @close="editingCapIndex = null; drawer = 'lamp'"
          @finished="editingCapIndex = null; drawer = 'lamp'; note = $event" />
        <div v-else class="modal-body">
        <fieldset class="board-fieldset" :disabled="busy">
          <p v-if="error" class="error">{{ error }}</p>
          <p v-if="note" class="notice-bar">{{ note }}</p>

          <!-- 1. Lamp Inspector Drawer -->
          <template v-if="drawer === 'lamp' && lamp">
            <small v-if="sharing.length > 1" class="muted">{{ t('work.stage.shared') }} · {{ sharing.join(" / ") }}</small>
            <label class="field">{{ t("studio.board.stepNameLabel") }}<input v-model="lamp.label" :placeholder="t('studio.board.stepNamePlaceholder')" /></label>
            <label class="field">{{ t("studio.board.stepDescLabel") }}<textarea v-model="lamp.description" rows="3" :placeholder="t('studio.board.stepDescPlaceholder')" /></label>
            <div class="kind-grid" :aria-label="t('studio.board.stepKindAria')">
              <button type="button" class="kind-opt" :class="{active: lamp.kind === 'delivery'}" :aria-pressed="lamp.kind === 'delivery'" @click="changeKind('delivery')">{{ t("studio.board.kindDelivery") }}</button>
              <button type="button" class="kind-opt" :class="{active: ['capture', 'action'].includes(lamp.kind)}" :aria-pressed="['capture', 'action'].includes(lamp.kind)" @click="forge(null)">{{ t("studio.board.kindExternal") }}</button>
              <button type="button" class="kind-opt" :class="{active: lamp.kind === 'sub_order'}" :aria-pressed="lamp.kind === 'sub_order'" @click="changeKind('sub_order')">{{ t('work.sub.kind') }}</button>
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
            <section v-if="['capture', 'action'].includes(lamp.kind)" class="bound-caps-box">
              <div class="bound-caps-head">
                <strong>{{ t("studio.board.boundCapsTitle", { count: lampCapabilities(lamp).length }) }}</strong>
                <small>{{ t("studio.board.boundCapsHint") }}</small>
              </div>
              <div v-if="lampCapabilities(lamp).length" class="bound-cap-list">
                <div v-for="(cap, idx) in lampCapabilities(lamp)" :key="cap.handler || cap.connector_tool || idx" class="bound-cap-card">
                  <div class="bound-cap-info">
                    <span class="bound-cap-kind">{{ cap.kind === "action" ? t("studio.board.capAction") : t("studio.board.capCapture") }}</span>
                    <span class="bound-cap-name">{{ capabilityEntryName(cap) }}</span>
                  </div>
                  <div class="bound-cap-actions">
                    <button class="btn ghost compact" type="button" @click="forge(idx)">{{ t("studio.board.editCapabilityBtn") }}</button>
                    <button class="btn ghost danger compact" type="button" @click="removeCapability(idx)">{{ t("studio.board.removeCapabilityBtn") }}</button>
                  </div>
                </div>
              </div>
              <p v-else class="hint" style="margin: 0">{{ t("studio.board.noCapabilityBound") }}</p>
              <button class="btn soft bound-cap-add" type="button" @click="forge(null)">
                {{ t("studio.board.addCapabilityBtn") }}
              </button>
            </section>
            <section v-if="lamp.kind !== 'sub_order'" class="required-files" :class="{ invalid: !validFiles(lamp.expected_files) }">
              <strong>{{ t("studio.board.requiredFilesTitle") }} <span class="required-mark">*</span></strong>
              <p class="hint">{{ t("studio.board.requiredFilesHint") }}</p>
              <div class="file-mode-tabs" role="group" :aria-label="t('studio.board.requiredFilesTitle')">
                <button type="button" class="btn ghost compact" :class="{ active: fileMode === 'any' }" @click="setFileMode('any')">{{ t("studio.board.fileModeAny") }}</button>
                <button type="button" class="btn ghost compact" :class="{ active: fileMode === 'ext' }" @click="setFileMode('ext')">{{ t("studio.board.fileModeExt") }}</button>
                <button type="button" class="btn ghost compact" :class="{ active: fileMode === 'named' }" @click="setFileMode('named')">{{ t("studio.board.fileModeNamed") }}</button>
              </div>
              <p v-if="fileMode === 'any'" class="hint file-any-note">{{ t("studio.board.fileModeAnyHint") }}</p>
              <template v-else>
                <div v-for="(pattern, index) in (lamp.expected_files?.length ? lamp.expected_files : [''])" :key="index" class="file-group">
                  <div v-for="(value, option) in String(pattern).split('|')" :key="option" class="file-declaration-row">
                    <label class="field">
                      {{ option ? t("studio.board.orPattern") : t("studio.board.filePattern", { n: Number(index) + 1 }) }}
                      <input :value="value" :placeholder="fileMode === 'ext' ? (option ? '*.csv' : '*.xlsx') : (option ? 'summary.md' : 'report.md')"
                        @input="editFileOption(Number(index), option, ($event.target as HTMLInputElement).value)" />
                    </label>
                    <button v-if="lamp.expected_files?.length > 1 || pattern" type="button" class="btn ghost compact"
                      :aria-label="t('studio.board.removeFileAria')" @click="editFileOption(Number(index), option)">×</button>
                  </div>
                  <button type="button" class="btn ghost compact" :disabled="!validFiles([String(pattern)])"
                    @click="setDeclaration(Number(index), pattern + '|')">{{ t("studio.board.addOption") }}</button>
                </div>
                <button class="btn ghost compact" @click="lamp.expected_files = [...(lamp.expected_files?.length ? lamp.expected_files : ['']), '']">{{ t("studio.board.addFileBtn") }}</button>
              </template>
              <p v-if="!validFiles(lamp.expected_files)" class="error">{{ t("studio.board.invalidFilesError") }}</p>
            </section>
            <section v-if="lamp.kind !== 'sub_order'" class="step-guidance-box">
              <div class="skill-choice">
                <label class="field">{{ t("studio.board.recommendedSkillLabel") }}
                  <select v-model="lamp.skill"><option :value="undefined">{{ t("studio.board.skillNone") }}</option><option v-for="s in visibleSkills" :key="s.name" :value="s.name">{{ s.title }} · {{ s.name }}</option></select>
                </label>
                <input v-model="skillSearch" :aria-label="t('studio.board.filterSkillAria')" :placeholder="t('studio.board.filterSkillPlaceholder')" type="search" />
              </div>
              <label class="field">
                {{ t("studio.board.stepPromptLabel") }}
                <textarea v-model="lamp.prompt" rows="3" :placeholder="t('studio.board.stepPromptPlaceholder')" />
              </label>
              <p class="hint" style="margin: 0">{{ t("studio.board.stepPromptHint") }}</p>
            </section>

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
              <label v-else class="field">{{ t("studio.board.metaTags") }}<input v-model="metaTags" :placeholder="t('studio.board.metaTagsPlaceholder')" :aria-invalid="invalidTags" @change="onMetaTagsChange" />
                <span v-if="invalidTags" class="error" role="alert">{{ t("studio.access.tagsLimit") }}</span>
              </label>
              <label class="field">{{ t("studio.board.metaDomain") }}<input v-model="draft.domain" :placeholder="t('studio.board.metaDomainPlaceholder')" /></label>
              <label class="field">
                {{ t("studio.board.metaVisibility") }}
                <select v-model="draft.visibility">
                  <option value="enterprise_archive">{{ t("studio.board.visEnterprise") }}</option>
                  <option value="private">{{ t("studio.board.visPrivate") }}</option>
                </select>
              </label>
            </div>
            <p class="visibility-callout" :class="{ 'is-private': draft.visibility === 'private' }">
              {{ t(draft.visibility === "private" ? "work.opening.privateDialogue" : "work.opening.sharedDialogue") }}
            </p>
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
                  <button v-if="route?.available_when && Object.keys(route.available_when).length" class="btn ghost sm"
                    type="button" @click="delete route.available_when">{{ t("work.stage.removeRule") }}</button>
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
              <div v-for="(rule, i) in draft.select" :key="i" class="toolbar">
                <code>{{ JSON.stringify(rule.when) }} → {{ rule.route }}</code>
                <button class="btn ghost sm" type="button" @click="draft.select.splice(Number(i), 1)">{{ t('work.stage.removeRule') }}</button>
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

          <template v-if="drawer === 'opening_preview' && previewDraft">
            <p class="hint">{{ t("studio.board.openingPreviewHint") }}</p>
            <OpeningCard sid="" :draft-preview="previewDraft" launch />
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
                <span class="material-name"><NavIcon name="file-text" :size="13" />{{ m.filename }}</span>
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
              <p class="visibility-callout" :class="{ 'is-private': draft.visibility === 'private' }" style="margin-top: 8px">
                {{ t(draft.visibility === "private" ? "work.opening.privateDialogue" : "work.opening.sharedDialogue") }}
              </p>
            </div>

            <p>{{ detail.access_mode === "scoped" ? t("studio.board.accessScoped", { groups: detail.access_groups, users: detail.access_members }) : t("studio.board.accessAll") }}</p>
            <VersionChanges v-if="detail.draft_diff" open :diff="detail.draft_diff" :version="detail.current_version" :route-labels="routeLabelMap" />
            <ul v-if="!detail.ready || !audit?.ok" class="issue-list">
              <li
                v-for="(issue, idx) in [...(detail.issues || []), ...(audit?.issues || [])].filter(
                  (item, pos, arr) => arr.findIndex((x) => x.message === item.message && x.handler === item.handler) === pos,
                )"
                :key="idx"
                class="issue-action-row"
              >
                <span><strong v-if="issue.system">{{ issue.system }} · {{ issue.capability_title || issue.reference }} · </strong>{{ issue.message }}</span>
                <button type="button" class="btn ghost compact" @click="fixIssue(issue)">
                  {{ issue.handler || ["kind", "title", "routes"].includes(issue.code) ? t("studio.board.fixNowBtn") : t("studio.board.askAssistantFixBtn") }}
                </button>
              </li>
            </ul>

            <section v-if="subWarnings.length" class="meta-section" role="status"><strong>{{ t('work.sub.warning') }}</strong><ul><li v-for="issue in subWarnings" :key="issue.message">{{ issue.message }}</li></ul></section>
            <section v-if="audit?.runtime_readiness?.length" class="meta-section" role="status">
              <strong>{{ t("studio.board.prodIssuesTitle") }}</strong>
              <p v-for="issue in audit.runtime_readiness" :key="issue.code + issue.system">
                {{ t(issue.code === 'prod_address' ? 'studio.board.missingAddress' : 'studio.board.missingCredentials',
                    { name: issue.system, count: issue.count }) }}
                <button v-if="detail.manage_connectors && issue.connector_id" class="btn ghost compact" @click="fixIssue(issue)">{{ t("studio.board.fixNowBtn") }}</button>
              </p>
            </section>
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
          <button class="btn primary" type="button" :disabled="busy || saving || invalidTags" @click="finishSettings">{{ t("studio.common.done") }}</button>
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
