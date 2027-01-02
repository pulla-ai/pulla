<script setup lang="ts">
import { externalStateBadge } from "../utils/workStatus";
import { streamTurn, formatTime, getToken } from "../api";
import { fileApi, type FileEntry, sizeLabel } from "../fileApi";
import { replyFiles } from "../utils/replyFiles";
import {relativeName, droppedFiles} from "../droppedFiles";
import { computed, defineAsyncComponent, inject, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import WorkLinks from "./work/WorkLinks.vue";
import { composerDraftsKey, draftKey } from "../utils/composerDrafts";
import { chatRenameKey, chatSearchKey, hasSavedReply, mergeHistory, updateSupplement, vSelectTitle, withSessionTitle, type Supplement } from "../utils/chatHistory";
import {
  dispatchInteractiveFreeText,
  findActiveInteractiveCard,
  isInteractiveFormCard,
  isInteractiveQuestionCard,
  resolveComposerSendMode,
} from "../utils/interactiveSend";
import { api, cleanDisplayPath, getActor, modelApi, request, type AskQuestion, type ChatSessionDetail, type ChatTurn, type InteractionField, type PendingExternalState, type TurnInterruptSummary, type TurnProgress, type WorkLinkItem, type WorkSummary, type WorkspaceFile, summarizeArgs, toolTitle, type ToolStep } from "../api";
import { designSession, domainText, orderPath, post, type CatalogueItem } from "../workApi";
import OpeningCard from "./work/OpeningCard.vue";
import CredentialSlotCard from "./work/CredentialSlotCard.vue";
import MarkdownText from "./MarkdownText.vue";
import TurnElapsed from "./TurnElapsed.vue";
import ModelSwitcher from "./ModelSwitcher.vue";
import ExecutionModePicker from "./ExecutionModePicker.vue";
import BrandMark from "./BrandMark.vue";
import NavIcon from "./NavIcon.vue";
import { executionApi, type ExecutionMode, type SessionPermission, type FullAutoConsent } from "../api";
const FileManager = defineAsyncComponent(() => import("./files/FileManager.vue"));
import MakeSkillButton from "./skills/MakeSkillButton.vue";
import ConfirmButton from "./ConfirmButton.vue";
import {
  LIVE_TOOLS_COLLAPSE_THRESHOLD,
  StreamTextBuffer,
  createThrottledRefresh,
  windowLiveTools,
  type LiveToolItem,
} from "../utils/livePerformance";
import { toolsOpenDefault } from "../prefs";
import { RouterLink, useRouter } from "vue-router";
import { t } from "../i18n";
import { zh, type MessageKey } from "../i18n/zh";

const router = useRouter();
const enteringStudio = ref(false);

const props = defineProps<{ sessionId: string; studio?: boolean; connectorStudio?: boolean; openingInPanel?: boolean; workPanelOpen?: boolean; switchingWork?: boolean;
  openingLaunchKey?: string; openingKind?: string; openingTemplate?: Pick<CatalogueItem, "kind" | "title" | "opening_fields">;
  createOpeningSession?: () => Promise<string>; saveOpeningEdits?: () => Promise<void> }>();
const emit = defineEmits<{
  deleted: [];
  changed: [];
  created: [id: string];
  updated: [detail: ChatSessionDetail];
  connectorChanged: [name: string, args: Record<string, unknown>];
  handoff: [];
  browser: [];
  workbench: [];
  filesOpen: [];
  launchTemplate: [template: CatalogueItem];
}>();
const detail = ref<ChatSessionDetail | null>(null);
const searchHit = inject(chatSearchKey, ref(null));
const liveProgress = ref<TurnProgress | null>(null);
const interruptSummary = ref<TurnInterruptSummary | null>(null);
const progressExpanded = ref(false);
const turnStartedAt = ref<string | number>(0);

function setTurnStarted(iso?: string) {
  const parsed = iso ? Date.parse(iso) : NaN;
  turnStartedAt.value = Number.isFinite(parsed) ? parsed : Date.now();
}

function clearTurnStarted() {
  turnStartedAt.value = 0;
}

const activeExternalBadge = computed(() => {
  const badge = externalStateBadge(
    t,
    liveProgress.value?.pending_external,
    detail.value?.work,
    undefined,
    liveProgress.value?.started_at,
  );
  if (!badge || badge.cls === "safe") return null;
  return badge;
});
const interruptExternalBadge = computed(() => interruptSummary.value
  ? externalStateBadge(t, interruptSummary.value.pending_external, detail.value?.work, interruptSummary.value)
  : null);
const pendingWorkStep = computed(() => detail.value?.work?.goal_met ? undefined : (detail.value?.work as import("../workApi").Order | undefined)?.steps?.find(s => s.waiting_confirm) ||
  ((detail.value?.work as import("../workApi").Order | undefined)?.preview ? { label: t("chat.externalAction") } : undefined));
const text = ref("");
const modelKey = "pulla.pendingModel:" + getActor();
const pendingModel = ref("");
try {
  if (!props.sessionId) pendingModel.value = localStorage.getItem(modelKey) || "";
} catch { /* storage unavailable */ }
watch(pendingModel, (v) => {
  try {
    if (v) localStorage.setItem(modelKey, v);
    else localStorage.removeItem(modelKey);
  } catch { /* storage unavailable */ }
});
async function applyPendingModel(sid: string) {
  const id = pendingModel.value;
  if (!id) return;
  try {
    await modelApi.setSessionModel(sid, id);
  } catch (err) {
    // The preset can disappear after the picker loaded. Only a confirmed
    // removal can fall back to the default on this newly created session.
    if ((err as { status?: number }).status !== 400) throw err;
    const { choices } = await modelApi.choices();
    if (choices.some(c => c.id === id)) throw err;
    if (pendingModel.value === id) pendingModel.value = "";
  }
}
const executionMode = ref<SessionPermission | null>(null);
const modeSaving = ref(false);
const modeError = ref("");
let modeGeneration = 0;
let draftModeSession = "";
let materializing: Promise<string> | undefined;
let draftPermission: {mode: ExecutionMode | ""; consent?: FullAutoConsent} | undefined;
async function ensureDraftSession(): Promise<string> {
  if (props.sessionId) return props.sessionId;
  if (materializing) return materializing;
  const launch = props.openingLaunchKey;
  const obtain = async () => {
    const sid = draftModeSession || (props.createOpeningSession ? await props.createOpeningSession() : (await api.createSession("")).id);
    if (launch !== props.openingLaunchKey) throw new Error(t("work.opening.cancelEphemeral"));
    draftModeSession = sid;
    if (draftPermission) {
      const choice = draftPermission;
      try {
        await executionApi.change(sid, choice.mode, false, choice.consent);
        draftPermission = undefined;
      } catch (err) {
        if (choice.mode === "full_auto" && (err as {status?: number}).status === 403) {
          draftPermission = {mode: "default"};
          await refreshMode();
        }
        throw err;
      }
    }
    await applyPendingModel(sid);
    return sid;
  };
  const operation = materializing = obtain();
  try { return await operation; } finally { if (materializing === operation) materializing = undefined; }
}
async function cancelDraftOpening() {
  if (materializing) await materializing.catch(() => {});
  if (draftModeSession && !props.sessionId) {
    await post("/api/work/open/cancel", {session_id: draftModeSession});
  }
}
let modeRefreshTimer: ReturnType<typeof setInterval>;

async function refreshMode() {
  if (modeSaving.value) return;
  const generation = ++modeGeneration;
  try {
    const sid = props.sessionId;
    const prefs = sid ? await executionApi.session(sid) : await executionApi.preferences();
    if (generation !== modeGeneration) return;
    modeError.value = "";
    if (!sid && draftPermission?.mode === "full_auto" &&
        (!prefs.allow_full_auto || draftPermission.consent?.policy_revision !== prefs.policy_revision)) draftPermission = {mode: "default"};
    executionMode.value = "effective_permission_level" in prefs ? prefs as SessionPermission : {
      ...prefs, permission_level: draftPermission?.mode || "", effective_permission_level: draftPermission?.mode || prefs.default_permission_level, full_auto_accepted_at: "",
    };
  } catch (err) {
    if (generation === modeGeneration) modeError.value = err instanceof Error ? err.message : String(err);
  }
}
function executionStorage(event: StorageEvent) {
  if (event.key === "pulla.execution.updated") void refreshMode();
}
async function changeMode(mode: ExecutionMode | "", makeDefault = false, consent?: FullAutoConsent) {
  if (modeSaving.value || (!props.sessionId && busy.value)) return false;
  const generation = ++modeGeneration;
  const original = props.sessionId;
  modeSaving.value = true;
  modeError.value = "";
  try {
    if (!original && !draftModeSession) {
      const prefs = mode === "full_auto" && consent ? await executionApi.validate(consent)
        : makeDefault && mode && mode !== "full_auto" ? await executionApi.defaultMode(mode) : await executionApi.preferences();
      if (generation !== modeGeneration) return false;
      draftPermission = { mode, consent: consent ? { ...consent, policy_revision: prefs.policy_revision } : undefined };
      executionMode.value = { ...prefs, permission_level: mode, effective_permission_level: mode || prefs.default_permission_level, full_auto_accepted_at: "" };
      if (makeDefault) localStorage.setItem("pulla.execution.updated", String(Date.now()));
      return true;
    }
    const sid = original || draftModeSession;
    if (!original) await applyPendingModel(sid);
    if (generation !== modeGeneration) return false;
    const updated = await executionApi.change(sid, mode, makeDefault, consent);
    if (generation !== modeGeneration) return false;
    executionMode.value = updated;
    localStorage.setItem("pulla.execution.updated", String(Date.now()));
    if (!original) emit("created", sid);
    return true;
  } catch (err) {
    if (generation === modeGeneration) {
      modeError.value = err instanceof Error ? err.message : String(err);
      // Refresh the enterprise switch if an administrator revoked consent while the dialog was open.
      if ((err as { status?: number }).status === 403) {
        if (executionMode.value) executionMode.value.allow_full_auto = false;
      }
    }
    return false;
  } finally {
    if (generation === modeGeneration) modeSaving.value = false;
  }
}
const confirmDeleteSession = ref(false);
const contextOpen = ref(false);
const moreAlignLeft = ref(false);
const moreWrap = ref<HTMLElement | null>(null);
function mention(value:string){text.value+=value;nextTick(()=>composerBox.value?.focus())}
async function enterTemplateStudio() {
  const card = detail.value?.work_card;
  if (!card || card.type !== "template_design" || enteringStudio.value) return;
  enteringStudio.value = true;
  error.value = "";
  try {
    if (props.sessionId) {
      await uploadPending(props.sessionId);
    }
    const targetUrl = await designSession(undefined, undefined, false, props.sessionId || undefined, {
      title: String(card.title || "").trim(),
      brief: String(card.brief || "").trim(),
      domain: String(card.domain || "general").trim(),
    });
    if (props.sessionId) {
      await post("/api/work/open/cancel", { session_id: props.sessionId }).catch(() => {});
    }
    await router.push(targetUrl);
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  } finally {
    enteringStudio.value = false;
  }
}

async function dismissTemplateDesignCard() {
  if (!props.sessionId) return;
  try {
    await post("/api/work/open/cancel", { session_id: props.sessionId });
    await syncWork();
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  }
}

let workSync = 0;
function applyWork(order: import("../workApi").Order) {
  if (!detail.value || detail.value.work_id !== order.order_id) return;
  ++workSync;
  detail.value = { ...detail.value, work: order, work_relay: undefined, work_card: undefined,
    last_interrupt_summary: undefined, turn_progress: undefined };
  emit("updated", detail.value);
}
async function syncWork(){
  if(!props.sessionId)return;
  const id = props.sessionId, generation = pumpGen.value, ticket = ++workSync;
  const latest = await api.getSession(id);
  if (ticket !== workSync || props.sessionId !== id || generation !== pumpGen.value) return;
  detail.value = mergeHistory(detail.value, latest);
  if (!turnId.value && !latest.active_turn_id && latest.messages.at(-1)?.role === "assistant") {
    resetLiveReply();
    if (failed.value?.code === "stream") failed.value = savedFailure(latest.messages.at(-1));
  }
  emit("updated", detail.value);
  if(detail.value.active_turn_id && !busy.value){
    turnId.value=detail.value.active_turn_id;
    busy.value=true;
    void pump(props.sessionId,turnId.value,detail.value.pending_permissions||[]);
  }
}
async function importedMaterials(){
  const instruction = t("chat.importedMaterialsPrompt");
  if(busy.value && turnId.value) await api.supplementTurn(props.sessionId,turnId.value,instruction);
  else await api.sendChat(props.sessionId,instruction,true);
  await syncWork();
}
const credentialCards = computed(() => {
  const card = detail.value?.work_card;
  return card?.type === "credential_slot" ? [card, ...(card.pending_slots || [])] : [];
});
const credentialFeedback = ref<Record<string, string>>({});
watch(() => props.sessionId, () => { credentialFeedback.value = {}; });
async function credentialDone(card: import("../workApi").WorkCard, saved?: { keys: string[]; retest?: string[]; changed_keys?: string[] }) {
  const env = t(card.environment === "prod" ? "chat.envProd" : "chat.envTest");
  const slot = card.slot || "";
  const label = env + " · " + slot;
  credentialFeedback.value[label] = label + " · " + t(saved ? "work.cred.saved" : "work.cred.skipped")
    + (saved?.retest?.length ? " · " + t("work.cred.retest", {
      fields: saved.changed_keys?.join(", ") || "", names: saved.retest.join(", "),
    }) : "");
  await syncWork();
  if (saved && props.sessionId === card.session_id)
    await relayWork(t("chat.credentialSavedRelay", { env, slot, keys: saved.keys.join(t("chat.listSeparator")) }));
}
const actionBusy = ref(false);
const relayUnknown = ref(false);
async function relayWork(instruction: string, relayId?: string, retryTurn?: string | null, manualRetry = false) {
  const sid = props.sessionId;
  if (!sid || !instruction.trim() || actionBusy.value) return;
  actionBusy.value = true;
  relayUnknown.value = false;
  try {
    if (relayId) await api.startRelay(sid, relayId, retryTurn, manualRetry);
    else if (busy.value && turnId.value) await api.supplementTurn(sid, turnId.value, instruction);
    else await api.sendChat(sid, instruction, true);
  } catch (err) {
    if (sid === props.sessionId) {
      if (relayId && (err as { status?: number })?.status !== 409) relayUnknown.value = true;
      else error.value = err instanceof Error ? err.message : t("work.operationFailed");
    }
  } finally {
    actionBusy.value = false;
    if (sid === props.sessionId) {
      try { await syncWork(); relayUnknown.value = false; }
      catch { relayUnknown.value = true; }
    }
  }
}
watch(() => detail.value?.work?.revision, (revision, previous) => {
  if (revision === undefined || previous === undefined || revision === previous) return;
  if (detail.value?.work?.goal_met || failed.value?.code === "confirmation_pending") failed.value = null;
  error.value = "";
  relayUnknown.value = false;
  interruptSummary.value = detail.value?.last_interrupt_summary ?? null;
  if (liveProgress.value) liveProgress.value.pending_external = detail.value?.turn_progress?.pending_external ?? null;
});
const workRelay = computed(() => {
  const relay = detail.value?.work_relay;
  if (detail.value?.active_turn_id || detail.value?.work?.goal_met || relay?.revision !== detail.value?.work?.revision) return;
  return relay;
});
const suggestion = computed(() => detail.value?.work_suggestion);
async function resolveSuggestion(confirm: boolean) {
  const sid = props.sessionId;
  if (!suggestion.value || actionBusy.value) return;
  actionBusy.value = true;
  try {
    await post("/api/sessions/" + sid + "/work-suggestion", { id: suggestion.value.id, confirm });
  } catch (e) { error.value = e instanceof Error ? e.message : t("work.operationFailed"); }
  finally {
    actionBusy.value = false;
    if (sid === props.sessionId) await syncWork();
  }
}
const previewPath = ref("");
function previewReplyFile(path: string) {
  if (fileManager.value && !fileManager.value.canLeave()) return;
  previewPath.value = path;
  if (!showFiles.value) toggleFiles();
}
async function downloadReplyFile(file: WorkspaceFile) {
  try { await api.downloadFile(props.sessionId, file.path); }
  catch (e) { error.value = e instanceof Error ? e.message : String(e); }
}
function closeFiles() {
  if (fileManager.value && !fileManager.value.canLeave()) return;
  previewPath.value = "";
  showFiles.value = false;
}
function toggleFiles() {
  if (showFiles.value) { closeFiles(); return; }
  showFiles.value = !showFiles.value;
  showBind.value = false;
  if (showFiles.value) {
    emit("filesOpen");
    void refreshFiles();
  }
}
function focusWorkResponse(kind: "suggestion" | "relay") {
  nextTick(() => {
    const panel = scroller.value?.querySelector<HTMLElement>(`[data-work-response="${kind}"]`);
    panel?.scrollIntoView({ block: "center" });
    panel?.focus({ preventScroll: true });
  });
}
defineExpose({applyWork,focusWorkResponse,syncWork,mention,uploadPending,importedMaterials,relayWork,closeFiles,ensureDraftSession,cancelDraftOpening});
const error = ref("");
const busy = ref(false);
const status = ref("");
const streamText = ref("");
const streamId = ref("");
const turnId = ref("");
const fileInput = ref<HTMLInputElement | null>(null);
const files = ref<WorkspaceFile[]>([]);
const fileManager = ref<InstanceType<typeof FileManager> | null>(null);
const editingTitle = ref(false);
const titleDraft = ref("");

type PermissionCard = {
  kind?: "permission" | "question" | "form";
  request_id: string;
  tool: string;
  questions?: AskQuestion[];
  title?: string;
  description?: string;
  fields?: InteractionField[];
  confirm_label?: string;
  cancel_label?: string;
  reason?: string;
  explicit_confirm?: boolean;
  arguments?: Record<string, unknown>;
  expires_at?: string;
};
const permissions = ref<PermissionCard[]>([]);
const workQuestionResult = ref("");
const questionDrafts = ref<Record<string, Record<string, string | string[]>>>({});
const questionOthers = ref<Record<string, Record<string, string>>>({});
const formDrafts = ref<Record<string, Record<string, string | number | boolean>>>({});
const failed = ref<{ message: string; code: string; detail?: string } | null>(null);
const GENERIC_REASONS = new Set([
  "\u547d\u4ee4\u9700\u8981\u786e\u8ba4",
  "MCP \u5de5\u5177\u9700\u8981\u786e\u8ba4",
  "\u6309\u4f60\u7684\u8bbe\u7f6e\uff0c\u4f7f\u7528\u524d\u9700\u8981\u786e\u8ba4",
]);

function failFrom(err: unknown): { message: string; code: string; detail?: string } {
  const status = (err as { status?: number }).status;
  const raw = err instanceof Error ? err.message : "";
  if (status && status >= 500) {
    return { message: t("chat.errServerRetry"), code: "internal", detail: t("chat.requestFailedCode", { status }) };
  }
  if (status === 401 || status === 403) {
    return { message: t("chat.errAuth"), code: "auth", detail: raw || undefined };
  }
  if (status && status >= 400) {
    const generic = /(\u8bf7\u6c42\u5931\u8d25\uff08\d+\uff09|Request failed \(\d+\))/.test(raw);
    return { message: raw && !generic ? raw : t("chat.errTurnFailed"), code: "internal", detail: raw || t("chat.requestFailedCode", { status }) };
  }
  return { message: t("chat.errNetwork"), code: "network", detail: raw || undefined };
}

function cardCommand(card: PermissionCard): string {
  const args = card.arguments;
  if (!args || typeof args !== "object") return "";
  if (typeof args.command === "string" && args.command.trim()) return args.command;
  if (typeof args.cmd === "string" && args.cmd.trim()) return args.cmd;
  if (typeof args.path === "string" && Object.keys(args).length === 1) return args.path;
  if (typeof args.url === "string" && Object.keys(args).length === 1) return args.url;
  try {
    return JSON.stringify(args, null, 2);
  } catch {
    return summarizeArgs(args);
  }
}

function cardReason(card: PermissionCard): string {
  const reason = (card.reason || "").trim();
  return reason && !GENERIC_REASONS.has(reason) ? reason : "";
}
const works = ref<WorkSummary[]>([]);
const bindChoice = ref("");
const showFiles = ref(false);
const showBind = ref(false);
const stopping = ref(false);
const pumpGen = ref(0);
let turnStreamAbort: AbortController | null = null;
let finalSnapshot: Promise<ChatSessionDetail> | null = null;
let sending: { session: string | undefined; cancelled: boolean; posted: boolean } | null = null;
const streamBuffer = new StreamTextBuffer((next) => {
  streamText.value = next;
}, 120);
let syncWorkTimer: ReturnType<typeof setTimeout> | null = null;
let lastWorkPushAt = 0;

function clearWorkSyncTimer() {
  if (syncWorkTimer !== null) {
    clearTimeout(syncWorkTimer);
    syncWorkTimer = null;
  }
}

function refreshVisibleWork() {
  if (!document.hidden && (detail.value?.work || detail.value?.work_card)) scheduleWorkSync();
}

function scheduleWorkSync() {
  if (Date.now() - lastWorkPushAt < 300) return;
  clearWorkSyncTimer();
  syncWorkTimer = setTimeout(() => {
    syncWorkTimer = null;
    void syncWork();
  }, 300);
}

function leaveTurn() {
  pumpGen.value++;
  turnStreamAbort?.abort();
  streamBuffer.flush();
  clearWorkSyncTimer();
  sending = null;
  turnId.value = "";
  busy.value = stopping.value = false;
  status.value = "";
  failed.value = null;
}
watch(pumpGen, () => {
  turnStreamAbort?.abort();
  finalSnapshot = null;
}, { flush: "sync" });
onUnmounted(leaveTurn);
const turns = computed(() => detail.value?.messages || []);
const replySaved = computed(() => hasSavedReply(turns.value, streamId.value));
const isDraft = computed(() => !props.sessionId);

function formatSize(size?: number) {
  if (!size) return "—";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${Math.round(size / 102.4) / 10} KB`;
  return `${Math.round(size / 1024 / 102.4) / 10} MB`;
}

function sourceLabel(skill: { mandatory?: boolean; source?: string; override?: string; version?: number | null; follow_latest?: boolean }) {
  if (skill.override === "workspace") return t("chat.skillSourceWorkspace");
  if (skill.source === "builtin") return t("chat.skillSourceBuiltin");
  if (skill.mandatory) return t("chat.skillSourceMandatory");
  if (skill.source === "personal") return t("chat.skillSourcePersonal");
  if (skill.follow_latest) return t("chat.skillSourceFollowLatest");
  if (skill.source === "enterprise" || skill.version != null) return t("chat.skillSourcePinned", { version: skill.version ?? "?" });
  return skill.source || "";
}

const filesDirty = ref(false);
async function doRefreshFiles() {
  if (!props.sessionId) {
    files.value = [];
    filesDirty.value = false;
    return;
  }
  const id = props.sessionId;
  const list = await api.listFiles(id);
  if (id !== props.sessionId) return;
  files.value = list.files.filter(file => file.path !== 'shared');
  filesDirty.value = false;
  if (showFiles.value) void fileManager.value?.refresh();
}
const fileRefresher = createThrottledRefresh(doRefreshFiles, 1500);
async function refreshFiles() {
  if (!props.sessionId) {
    files.value = [];
    filesDirty.value = false;
    return;
  }
  await fileRefresher.trigger({ immediate: true });
}
function scheduleToolFileRefresh() {
  if (showFiles.value) {
    void fileRefresher.trigger({ minIntervalMs: 1500 });
  } else {
    filesDirty.value = true;
    void fileRefresher.trigger({ minIntervalMs: 4000 });
  }
}

const failureLabels: Record<string, MessageKey> = {
  auth: "chat.errAuth",
  network: "chat.errNetwork",
  internal: "chat.errServerRetry",
  interrupted: "chat.errInterruptedRetry",
  stopped: "chat.errStoppedRetry",
};

function savedFailure(last?: ChatTurn) {
  if (last?.role !== "assistant") return null;
  const code = last.body.error_code || last.body.status || "";
  if (!last.body.error_code && !["error", "paused", "stopped"].includes(code)) return null;
  const label = failureLabels[code];
  return { code, message: label ? t(label) : last.body.text || t("chat.errTurnRetry") };
}

async function load() {
  relayUnknown.value = false;
  error.value = "";
  missing.value = false;
  if (!props.sessionId) {
    detail.value = null;
    files.value = [];
    return;
  }
  const sid = props.sessionId, generation = pumpGen.value;
  try {
    // Only explicit full-text search and export require the entire transcript.
    const snapshot = await api.getSession(sid, undefined, searchHit.value?.id === sid ? 0 : 48);
    if (generation !== pumpGen.value || sid !== props.sessionId) return;
    if (snapshot.source === "connector_studio" && !props.connectorStudio) {
      await router.replace("/admin/connectors/studio/" + encodeURIComponent(sid));
      return;
    }
    detail.value = snapshot;
    emit("updated", detail.value);
    void applySearchHit();
    if (locatedSeq.value == null) scrollToBottom();
    files.value = detail.value.files || [];
    if (detail.value.active_turn_id) {
      turnId.value = detail.value.active_turn_id;
      busy.value = true;
      interruptSummary.value = null;
      if (detail.value.turn_progress) {
        liveProgress.value = { ...detail.value.turn_progress };
        setTurnStarted(detail.value.turn_progress.started_at);
      }
      await pump(props.sessionId, detail.value.active_turn_id, detail.value.pending_permissions || []);
    } else {
      busy.value = false;
      status.value = "";
      liveProgress.value = null;
      clearTurnStarted();
      if (snapshot.messages.at(-1)?.role === "assistant") resetLiveReply();
      failed.value = detail.value.work?.goal_met ? null : savedFailure(detail.value.messages.at(-1));
      interruptSummary.value = detail.value.last_interrupt_summary || null;
    }
  } catch (item) {
    if (generation !== pumpGen.value || sid !== props.sessionId) return;
    const code = (item as { status?: number }).status;
    if (code === 404 || code === 400) {
      missing.value = true;
      detail.value = null;
      busy.value = false;
      return;
    }
    error.value = item instanceof Error ? item.message : t("chat.openSessionFailed");
  }
}

function phaseLabel(phase: string): string {
  const map: Record<string, string> = {
    preparing: t("chat.phasePreparing"),
    tools: t("chat.phaseTools"),
    container_starting: t("chat.phaseContainerStarting"),
    container: t("chat.phaseContainerReady"),
    recovering: t("chat.phaseRecovering"),
    retrying: t("chat.phaseRetrying"),
    running: t("chat.phaseRunning"),
    thinking: t("chat.phaseThinking"),
    tool: t("chat.phaseTool"),
    compacting: t("chat.phaseCompacting"),
  };
  return map[phase] || t("chat.statusReplying");
}

function isBrowserHandoff(data: { name?: unknown; arguments?: unknown }) {
  const name = String(data.name || "");
  const short = name.includes("__") ? name.split("__").pop() : name;
  if (short !== "Browser") return false;
  const args = data.arguments;
  return Boolean(args && typeof args === "object" && (args as { action?: string }).action === "handoff");
}

function isBrowserTool(data: { name?: unknown }) {
  const name = String(data.name || "");
  const short = name.includes("__") ? name.split("__").pop() : name;
  return short === "Browser" || short === "BrowserExecute";
}

const sawBrowser = ref(false);
const liveTasks = ref<{ task_id: string; status: string; title?: string; summary?: string }[]>([]);
async function cancelSupplement(id: string) {
  if (!props.sessionId || !turnId.value) return;
  try {
    await api.cancelSupplement(props.sessionId, turnId.value, id);
    const item = queuedSupplements.value.find(q => q.input_id === id);
    if (item) item.state = "cancelled";
    await syncWork();
  } catch (err) { error.value = err instanceof Error ? err.message : t("chat.cancelSupplementFailed"); }
}
const queuedSupplements = ref<Supplement[]>([]);
const visibleSupplements = computed(() => queuedSupplements.value.filter(s => s.text));
const liveTurnUserMessages = ref<{ id: string; text: string }[]>([]);
const activeInteractiveCard = computed(() => findActiveInteractiveCard(permissions.value));

function isTaskTerminal(status: string) {
  return status === "completed" || status === "failed" || status === "stopped" || status === "killed";
}

function taskStatusLabel(status: string) {
  const map: Record<string, string> = {
    running: t("chat.taskRunning"),
    pending: t("chat.taskPending"),
    completed: t("chat.taskCompleted"),
    failed: t("chat.taskFailed"),
    stopped: t("chat.taskStopped"),
    killed: t("chat.taskKilled"),
  };
  return map[status] || status;
}

async function stopBgTask(taskId: string) {
  if (!props.sessionId) return;
  try {
    await api.stopTask(props.sessionId, taskId);
    liveTasks.value = liveTasks.value.map((t) => (t.task_id === taskId ? { ...t, status: "stopped" } : t));
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("chat.stopTaskFailed");
  }
}

function toolLabel(name: string) {
  return toolTitle(name);
}

function isWorkRelayMessage(item: ChatTurn): boolean {
  return item.role === "user" && (item.body?.source === "work_relay" || !!item.body?.work_relay_id);
}

const workStepLabelMap = computed<Record<string, string>>(() => {
  const map: Record<string, string> = {};
  const w = detail.value?.work as import("../workApi").Order | undefined;
  for (const s of [...(w?.steps || []), ...(w?.closed_steps || []), ...(w?.not_reached_steps || [])]) {
    if (s?.id && s?.label) map[s.id] = s.label;
  }
  return map;
});

function friendlyToolArgs(args?: Record<string, unknown> | null, includeTech = false): string {
  if (!args) return "";
  if (includeTech) return cleanDisplayPath(summarizeArgs(args));
  const rawStep = typeof args.step === "string" ? args.step.trim() : "";
  if (rawStep && !args.intent && !args.title && !args.label && !args.filename) {
    const mapped = workStepLabelMap.value[rawStep];
    if (mapped) return mapped;
    if (/^[a-z][a-z0-9_.-]+$/i.test(rawStep)) return "";
  }
  let s = cleanDisplayPath(summarizeArgs(args));
  if (!s) return "";
  // Strip raw receipt/request IDs in default business mode.
  s = s.replace(/\brcpt_[A-Za-z0-9_-]+\b/g, "").replace(/\s{2,}/g, " ").trim();
  return s;
}

const showToolTech = ref<Record<number, boolean>>({});
const showLiveToolTech = ref(false);

const skipCard = computed(() => {
  const card = detail.value?.work_card;
  const order = detail.value?.work as import("../workApi").Order | undefined;
  if (!card || card.type !== "skip" || !card.step || !order || order.goal_met || order.frozen) return null;
  if (card.revision !== order.revision) return null;
  if (card.order_id && card.order_id !== order.order_id) return null;
  if (card.kind && card.kind !== order.kind) return null;
  if (!order.steps?.some((s) => s.id === card.step && s.state === "todo" && !s.waiting_confirm)) return null;
  return card;
});

const skipCardStepLabel = computed(() => {
  const card = skipCard.value;
  if (!card?.step) return "";
  return workStepLabelMap.value[card.step] || card.labels?.[card.step] || card.step;
});
const skipCardReason = ref("");
watch(
  skipCard,
  (card) => {
    skipCardReason.value = card?.reason || "";
  },
  { immediate: true },
);

async function approveSkipCard() {
  const card = skipCard.value;
  const order = detail.value?.work as import("../workApi").Order | undefined;
  if (!card?.step || !order || !props.sessionId || actionBusy.value) return;
  const effectiveReason = card.required_step ? skipCardReason.value.trim() : (card.reason || "");
  if (card.required_step && !effectiveReason) return;
  actionBusy.value = true;
  error.value = "";
  try {
    const label = skipCardStepLabel.value;
    const payload: Record<string, unknown> = {
      session_id: props.sessionId,
      step: card.step,
      revision: card.revision ?? order.revision,
      reason: effectiveReason,
      ...(card.required_step ? { allow_required: true } : {}),
    };
    if (detail.value?.model_configured !== false) {
      payload.relay = t("work.track.relaySkip", { label });
    }
    await post(`${orderPath(order.kind, order.order_id)}/steps/${encodeURIComponent(card.step)}/skip`, payload);
    await syncWork();
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    actionBusy.value = false;
  }
}

async function cancelSkipCard() {
  const card = skipCard.value;
  if (!card || !props.sessionId || actionBusy.value) return;
  actionBusy.value = true;
  error.value = "";
  try {
    await post("/api/work/open/cancel", { session_id: props.sessionId, revision: card.revision });
    actionBusy.value = false;
    if (detail.value?.model_configured !== false) {
      await relayWork(t("work.track.relayContinueStep"));
    } else {
      await syncWork();
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("work.operationFailed");
  } finally {
    actionBusy.value = false;
  }
}

function resetLiveReply() {
  streamBuffer.reset();
  streamText.value = "";
  streamId.value = "";
  liveTools.value = [];
  showAllLiveTools.value = false;
  liveWorkLinks.value = [];
  liveTasks.value = [];
  queuedSupplements.value = [];
  liveTurnUserMessages.value = [];
}

async function pump(sessionId: string, id: string, pending: PermissionCard[] = []) {
  const gen = pumpGen.value + 1;
  pumpGen.value = gen;
  const streamAbort = new AbortController();
  turnStreamAbort?.abort();
  turnStreamAbort = streamAbort;
  let after = 0;
  let finalStatus = "running";
  resetLiveReply();
  streamId.value = id;
  failed.value = null;
  workQuestionResult.value = "";
  permissions.value = pending;
  for (const card of permissions.value) {
    if (isFormCard(card)) ensureFormDraft(card);
  }
  turnId.value = id;
  stopping.value = false;
  status.value = t("chat.statusReplying");
  interruptSummary.value = null;
  progressExpanded.value = false;
  if (!liveProgress.value) {
    liveProgress.value = detail.value?.turn_progress
      ? { ...detail.value.turn_progress }
      : { action: t("chat.statusReplying"), started_at: new Date().toISOString(), produced_files: [], pending_external: null };
  }
  setTurnStarted(liveProgress.value.started_at);
  const mine = () => pumpGen.value === gen && props.sessionId === sessionId;
  // Reattach by the server's current turn ID. Never replay an input or a work command.
  function reconnect() {
    if (!mine() || busy.value) return;
    void syncWork().catch(() => {
      if (mine()) window.addEventListener("online", reconnect, { once: true });
    });
  }
  try {
    const deadline = Date.now() + 65 * 60 * 1000;
    for await (const page of streamTurn(sessionId, id, streamAbort.signal)) {
      if (Date.now() >= deadline) break;
      if (!mine()) return;
      for (const event of page.events) {
        after = event.seq;
        const data = event.data || {};
        if (stopping.value && !["text", "text_delta", "stopped"].includes(event.type)) continue;
        if (event.type === "text_delta" && typeof data.text === "string") {
          streamBuffer.appendDelta(data.text);
        }
        if (event.type === "text" && typeof data.text === "string") {
          streamBuffer.replace(data.text);
        }
        if (event.type === "work_focus" && data.work && detail.value?.id === sessionId) {
          const nextWork = data.work as import("../workApi").Order;
          lastWorkPushAt = Date.now();
          clearWorkSyncTimer();
          ++workSync;
          detail.value = { ...detail.value, work: nextWork, work_kind: nextWork.kind, work_id: nextWork.order_id, work_card: undefined };
          emit("updated", detail.value);
        }
        if (event.type === "work_card" && data.card && detail.value && detail.value.id === sessionId) {
          lastWorkPushAt = Date.now();
          clearWorkSyncTimer();
          detail.value = { ...detail.value, work_card: data.card as import("../workApi").WorkCard, work_queue: (data.queue as ChatSessionDetail["work_queue"]) ?? detail.value.work_queue };
          emit("updated", detail.value);
        }
        if (event.type === "work_links" && Array.isArray(data.items)) {
          liveWorkLinks.value = data.items as WorkLinkItem[];
        }
        if (event.type === "context" && detail.value && typeof data.context_tokens === "number") {
          const limit = Number(data.context_limit || detail.value.usage?.context_limit || 200000);
          detail.value.usage = {
            ...detail.value.usage,
            context_tokens: data.context_tokens,
            context_source: "model_request",
            context_limit: limit,
            ratio: typeof data.ratio === "number" ? data.ratio : data.context_tokens / limit,
            ...(typeof data.turn_input_tokens === "number" ? { turn_input_tokens: data.turn_input_tokens } : {}),
            ...(typeof data.turn_output_tokens === "number" ? { turn_output_tokens: data.turn_output_tokens } : {}),
            ...(typeof data.turn_cache_tokens === "number" ? { turn_cache_tokens: data.turn_cache_tokens } : {}),
          };
        }
        if (event.type === "usage" && detail.value) {
          const prev = detail.value.usage || {};
          const limit = Number(data.context_limit || prev.context_limit || 200000);
          const ctxTokens = typeof data.context_tokens === "number" ? data.context_tokens : prev.context_tokens ?? null;
          detail.value.usage = {
            ...prev,
            input_tokens: Number(prev.input_tokens || 0) + Number(data.input_tokens || 0),
            output_tokens: Number(prev.output_tokens || 0) + Number(data.output_tokens || 0),
            turn_input_tokens: 0,
            turn_output_tokens: 0,
            turn_cache_tokens: 0,
            context_tokens: ctxTokens,
            context_limit: limit,
            ratio: ctxTokens != null && limit ? Math.min(1, ctxTokens / limit) : prev.ratio ?? null,
          };
        }
        if (event.type === "progress") {
          liveProgress.value = {
            action: String(data.action || status.value || t("chat.statusReplying")),
            retry_reason: typeof data.retry_reason === "string" && data.retry_reason ? data.retry_reason : null,
            retry_count: typeof data.retry_count === "number" ? data.retry_count : 0,
            started_at: typeof data.started_at === "string" ? data.started_at : liveProgress.value?.started_at,
            produced_files: Array.isArray(data.produced_files) ? data.produced_files.map(String) : [],
            pending_external: (data.pending_external as PendingExternalState | null) ?? null,
          };
          if (typeof data.started_at === "string" && data.started_at) {
            setTurnStarted(data.started_at);
          }
        }
        if ((event.type === "stopped" || event.type === "error") && data.interrupt_summary && typeof data.interrupt_summary === "object") {
          interruptSummary.value = data.interrupt_summary as TurnInterruptSummary;
        }
        if (event.type === "compact") status.value = t("chat.phaseCompacting");
        if (event.type === "status") status.value = phaseLabel(String(data.phase || ""));
        if (event.type === "tool" && data.name) status.value = t("chat.toolStatusRunning", { label: toolLabel(String(data.name)) });
        if (event.type === "tool" && isBrowserHandoff(data)) emit("handoff");
        if (event.type === "tool" && data.phase === "start" && isBrowserTool(data)) {
          sawBrowser.value = true;
          emit("browser");
        }
        if (event.type === "work_question_closed" && data.request_id) {
          const rid = String(data.request_id);
          permissions.value = permissions.value.filter(card => card.request_id !== rid);
          delete questionDrafts.value[rid];
          delete questionOthers.value[rid];
          delete formDrafts.value[rid];
          workQuestionResult.value = String(data.text || "");
        }
        if (event.type === "permission" && data.request_id) {
          if (!permissions.value.some((card) => card.request_id === data.request_id)) {
            const card = data as PermissionCard;
            if (isFormCard(card)) ensureFormDraft(card);
            permissions.value = [...permissions.value, card];
          }
        }
        if (event.type === "tool" && data.name) {
          const toolName = String(data.name);
          if (data.phase === "start") {
            const args = (data.arguments as Record<string, unknown>) || {};
            liveTools.value.push({
              stepNumber: liveTools.value.length + 1,
              name: toolName,
              title: toolTitle(toolName),
              argsSummary: summarizeArgs(args),
              arguments: args,
              running: true,
            });
          } else {
            const rawIndex = typeof data.index === "number" ? data.index : liveTools.value.length - 1;
            const targetIndex = rawIndex >= 0 ? rawIndex : liveTools.value.length;
            const existing = liveTools.value[targetIndex];
            const outText =
              typeof data.output === "string"
                ? data.output
                : data.output
                  ? JSON.stringify(data.output)
                  : "";
            if (existing) {
              existing.running = false;
              existing.ok = data.ok !== false;
              existing.error = (data.error as string) || null;
              existing.output = outText;
              existing.duration_ms = (data.duration_ms as number) ?? null;
            } else {
              liveTools.value[targetIndex] = {
                stepNumber: targetIndex + 1,
                name: toolName,
                title: toolTitle(toolName),
                argsSummary: "",
                running: false,
                ok: data.ok !== false,
                error: (data.error as string) || null,
                output: outText,
                duration_ms: (data.duration_ms as number) ?? null,
              };
            }
          }
        }
        if (event.type === "tool" && data.phase !== "start") {
          // A tool that ran or was refused closes its card.
          permissions.value = permissions.value.filter((card) => card.tool !== data.name);
          const shortName = String(data.name || "").split("__").pop() || "";
          if (props.connectorStudio && data.ok !== false && ["UpsertEnterpriseConnector","RegisterConnectorMcpSource","SaveConnectorCapability","BatchSaveConnectorCapabilities","TestConnectorCapability"].includes(shortName)) {
            const step = liveTools.value[typeof data.index === "number" ? data.index : liveTools.value.length - 1];
            emit("connectorChanged", shortName, step?.arguments || {});
          }
          if (
            [
              "BindConnectorCapability",
              "AdoptSealedLibraryTool",
              "OpenWork",
              "PutWorkSlot",
              "CaptureWorkSlot",
              "CompleteWorkStep",
              "PrepareWorkAction",
              "ConfirmWorkEvidence",
              "SkipWorkStep",
              "RedoWorkStep",
              "CloseWorkStep",
              "RestoreWorkStep",
              "ReconcileWorkEffect",
              "PutWorkArtifact",
              "UpsertLamp",
              "ReorderLamps",
              "RemoveLamp",
              "UpdateBoardMeta",
              "ForgeSealedHandler",
              "RequestCredentialSlot",
            ].includes(shortName)
          ) {
            scheduleWorkSync();
          }
          if (
            [
              "Write",
              "Edit",
              "WriteWorkspaceFile",
              "CopyGrantedFile",
              "RestoreWorkFile",
              "ReadArchivedWork",
              "PutWorkArtifact",
              "Bash",
            ].includes(shortName)
          ) {
            scheduleToolFileRefresh();
          }
        }
        if (event.type === "confirmation_pending") {
          failed.value = { message: String(data.message), code: "confirmation_pending" };
        }
        if (event.type === "error" && data.message) {
          failed.value = { message: String(data.message), code: String(data.code || "internal") };
        }
        if (event.type === "task" && data.task_id) {
          const tid = String(data.task_id);
          const nextTask = {
            task_id: tid,
            status: String(data.status || "running"),
            title: String(data.title || ""),
            summary: String(data.summary || ""),
          };
          const idx = liveTasks.value.findIndex((t) => t.task_id === tid);
          if (idx >= 0) {
            const copy = [...liveTasks.value];
            copy[idx] = { ...copy[idx], ...nextTask, title: nextTask.title || copy[idx].title };
            liveTasks.value = copy;
          } else {
            liveTasks.value = [...liveTasks.value, nextTask];
          }
        }
        if (event.type === "interaction_free_text" && data.request_id) {
          const rid = String(data.request_id);
          permissions.value = permissions.value.filter((card) => card.request_id !== rid);
          delete questionDrafts.value[rid];
          delete questionOthers.value[rid];
          delete formDrafts.value[rid];
          const ftext = String(data.text || "").trim();
          if (ftext && !liveTurnUserMessages.value.some((m) => m.id === rid)) {
            liveTurnUserMessages.value = [...liveTurnUserMessages.value, { id: rid, text: ftext }];
          }
        }
        if ((event.type === "supplement" || event.type === "supplement_user") && data.input_id) {
          updateSupplement(queuedSupplements.value, {
            input_id: String(data.input_id), state: String(data.state || "queued"),
            text: String(data.text || ""), source: typeof data.source === "string" ? data.source : undefined,
          });
        }
      }
      finalStatus = page.turn.status;
      if (page.turn.status !== "running") {
        streamBuffer.flush();
        break;
      }

    }
  } catch (item) {
    if (mine()) failed.value = { ...failFrom(item), code: "stream", message: t("chat.errStreamDisconnected") };
  } finally {
    streamAbort.abort();
    if (mine()) {
      streamBuffer.flush();
      clearWorkSyncTimer();
      status.value = "";
      stopping.value = false;
      clearTurnStarted();
      permissions.value = [];
      turnId.value = "";
      busy.value = false;
      if (filesDirty.value) void refreshFiles();
      if (finalStatus === "error" && !failed.value) failed.value = { message: t("chat.errServerRetry"), code: "internal" };
      if (finalStatus === "stopped" && !failed.value) failed.value = { message: t("chat.errStoppedRetry"), code: "stopped" };
      try {
        // The final snapshot supersedes refreshes started by earlier tool events.
        const ticket = ++workSync;
        finalSnapshot = api.getSession(sessionId, AbortSignal.timeout(5000));
        const latest = await finalSnapshot;
        if (mine() && ticket === workSync) {
          detail.value = mergeHistory(detail.value, latest);
          const last = latest.messages.at(-1);
          if (last?.role === "assistant" && (replySaved.value || !latest.active_turn_id || finalStatus !== "running")) {
            resetLiveReply();
            if (failed.value?.code === "stream") failed.value = savedFailure(last);
          }
          emit("updated", detail.value);
          if (latest.active_turn_id) {
            if (latest.active_turn_id === id) window.setTimeout(reconnect, 1500);
            else {
              busy.value = true;
              liveProgress.value = null;
              void pump(sessionId, latest.active_turn_id, latest.pending_permissions || []);
            }
            return;
          }
          liveProgress.value = null;
          if (finalStatus === "done") {
            interruptSummary.value = null;
          } else if (latest.last_interrupt_summary) {
            interruptSummary.value = latest.last_interrupt_summary;
          }
        }
      } catch {
        if (mine()) window.setTimeout(reconnect, 1500);
      } finally {
        if (mine()) finalSnapshot = null;
      }
    }
  }
}


function showLocalUser(message: string) {
  const existing = detail.value?.messages || [];
  const last = existing[existing.length - 1];
  if (last?.role === "user" && (last.body?.text || "") === message) return;
  const seq = (typeof last?.seq === "number" ? last.seq : existing.length) + 1;
  const now = new Date().toISOString();
  const currentTitle = detail.value?.title || "";
  const title =
    !currentTitle || currentTitle === "\u65b0\u4f1a\u8bdd" || currentTitle === "\u65b0\u5bf9\u8bdd" || currentTitle === "New Chat"
      ? message.slice(0, 40)
      : currentTitle;
  const base =
    detail.value ||
    ({
      id: props.sessionId || "",
      kind: "chat",
      title,
      preview: message,
      created_at: now,
      updated_at: now,
      messages: [],
      files: [],
      skills: [],
      model_configured: true,
      browser: { available: false },
    } as ChatSessionDetail);
  detail.value = {
    ...base,
    title,
    updated_at: now,
    messages: [...existing, { seq, role: "user", body: { text: message }, created_at: now } as ChatTurn],
  };
  emit("updated", detail.value);
}

async function finishPreviousTurn(sid: string, id: string, generation: number) {
  const current = () => props.sessionId === sid && pumpGen.value === generation && !stopping.value;
  for (const delay of [0, 150, 350, 700, 1000]) {
    if (delay) await new Promise(resolve => setTimeout(resolve, delay));
    if (!current()) return false;
    const latest = await api.getSession(sid).catch(() => null);
    if (!latest || !current()) return false;
    if (latest.active_turn_id === id) continue;
    if (latest.active_turn_id) return false;
    leaveTurn();
    resetLiveReply();
    detail.value = mergeHistory(detail.value, latest);
    emit("updated", detail.value);
    return true;
  }
  return false;
}

async function send(redirect?: PermissionCard) {
  if (modeSaving.value || supplementing.value || !composerKey.value || props.switchingWork) return;
  const epoch = draftEpoch;
  if (!(await readingFiles)) return;
  // Don't discard the last streamed answer while its saved copy is still in flight.
  if (finalSnapshot) {
    const generation = pumpGen.value, draft = text.value;
    await finalSnapshot.catch(() => null);
    if (generation !== pumpGen.value || draft !== text.value) return;
  }
  if (epoch !== draftEpoch || props.switchingWork) return;
  const typed = text.value;
  let message = typed.trim();
  if (!message && !pendingFiles.value.length && !uploadedDraftPaths.value.length) return;
  if (!message) message = t("chat.defaultAttachmentMsg");
  const replyTo = redirect ?? activeInteractiveCard.value;
  const sendMode = resolveComposerSendMode({
    busy: busy.value,
    activeInteractiveCard: replyTo,
  });
  if (sendMode === "interactive_free_text" && replyTo && props.sessionId) {
    const sid = props.sessionId;
    const card = replyTo;
    let payload = message;
    error.value = "";
    supplementing.value = true;
    try {
      await props.saveOpeningEdits?.();
      if (props.sessionId !== sid || epoch !== draftEpoch || props.switchingWork) return;
      if (pendingFiles.value.length || uploadedDraftPaths.value.length) {
        payload = withAttachments(message, await uploadPending(sid));
        await refreshFiles();
      }
      if (props.sessionId !== sid || epoch !== draftEpoch || props.switchingWork) return;
      await dispatchInteractiveFreeText({
        sessionId: sid,
        card,
        message: payload,
        deny: !!redirect,
        resolvePermission: api.resolvePermission,
        removeCard: (rid) => {
          if (props.sessionId !== sid || epoch !== draftEpoch) return;
          permissions.value = permissions.value.filter((item) => item.request_id !== rid);
          delete questionDrafts.value[rid];
          delete questionOthers.value[rid];
          delete formDrafts.value[rid];
        },
        appendLiveUserMessage: (entry) => {
          if (props.sessionId !== sid || epoch !== draftEpoch) return;
          if (!liveTurnUserMessages.value.some((m) => m.id === entry.id)) {
            liveTurnUserMessages.value = [...liveTurnUserMessages.value, entry];
          }
        },
      });
      if (props.sessionId !== sid || epoch !== draftEpoch) return;
      if (text.value === typed) text.value = "";
      uploadedDraftPaths.value = [];
      follow.value = true;
      nextTick(() => scrollToBottom());
    } catch (item) {
      if (props.sessionId !== sid || epoch !== draftEpoch) return;
      error.value = item instanceof Error ? item.message : t("chat.permissionSubmitFailed");
    } finally {
      supplementing.value = false;
    }
    return;
  }
  let nextTurn = false;
  if (sendMode === "supplement") {
    if (!props.sessionId || !turnId.value || stopping.value || supplementing.value) return;
    const sid = props.sessionId, id = turnId.value, generation = pumpGen.value;
    let supplement = message;
    error.value = "";
    supplementing.value = true;
    try {
      await props.saveOpeningEdits?.();
      if (props.sessionId !== sid || epoch !== draftEpoch || props.switchingWork) return;
      if (pendingFiles.value.length || uploadedDraftPaths.value.length) {
        supplement = withAttachments(message, await uploadPending(sid));
        await refreshFiles();
      }
      if (props.sessionId !== sid || epoch !== draftEpoch || props.switchingWork) return;
      const res = await api.supplementTurn(sid, id, supplement);
      if (props.sessionId !== sid || epoch !== draftEpoch) return;
      if (text.value === typed) text.value = "";
      uploadedDraftPaths.value = [];
      if (turnId.value !== id || generation !== pumpGen.value) return;
      updateSupplement(queuedSupplements.value, { input_id: res.input_id, text: supplement, state: res.state || "queued" });
      if (!liveTurnUserMessages.value.some(m => m.id === res.input_id)) {
        liveTurnUserMessages.value = [...liveTurnUserMessages.value, { id: res.input_id, text: supplement }];
      }
      follow.value = true;
      nextTick(() => scrollToBottom());
    } catch (item) {
      // Replay only a definitive pre-delivery rejection. A lost response may already have reached the model.
      if ((item as {code?: string}).code === "turn_input_closed") nextTurn = await finishPreviousTurn(sid, id, generation);
      if (props.sessionId !== sid || epoch !== draftEpoch) return;
      if (!nextTurn) error.value = item instanceof Error ? item.message : t("chat.supplementFailed");
    } finally {
      supplementing.value = false;
    }
    if (!nextTurn) return;
  }
  const previousSeq = detail.value?.messages.at(-1)?.seq || 0;
  const launch = props.openingLaunchKey;
  const attempt = { session: props.sessionId, cancelled: false, posted: false };
  sending = attempt;
  pumpGen.value++;
  const current = () => sending === attempt && !attempt.cancelled && props.sessionId === attempt.session && launch === props.openingLaunchKey;
  // Saving an opening card or uploading files can outlive the current focus. Keep
  // the text in its draft until the actual POST, not just until the button click.
  const stillPreparing = () => {
    if (!current()) return false;
    if (epoch === draftEpoch && !props.switchingWork) return true;
    busy.value = false;
    status.value = "";
    return false;
  };
  const beginPost = () => {
    attempt.posted = true;
    if (text.value === typed) text.value = "";
    showLocalUser(message);
    follow.value = true;
  };
  const acknowledge = async (sid: string, id?: string) => {
    if (current() && epoch === draftEpoch) return true;
    if (attempt.cancelled && sid && id) await api.stopTurn(sid, id, AbortSignal.timeout(2800)).catch(() => {});
    return false;
  };
  error.value = "";
  failed.value = null;
  busy.value = true;
  status.value = t("chat.statusReplying");
  if (editingSeq.value != null && props.sessionId) {
    try {
      const rewound = await api.rewindSession(props.sessionId, editingSeq.value);
      if (!stillPreparing()) return;
      detail.value = rewound;
      emit("updated", detail.value);
    } catch (item) {
      if (!stillPreparing()) return;
      error.value = item instanceof Error ? item.message : t("chat.editMessageFailed");
      busy.value = false;
      status.value = "";
      return;
    }
    editingSeq.value = null;
  }
  try {
    await props.saveOpeningEdits?.();
    if (!stillPreparing()) return;
    if (!props.sessionId && (props.createOpeningSession || draftModeSession || draftPermission || pendingFiles.value.length || uploadedDraftPaths.value.length || pendingModel.value)) {
      // Apply draft settings before any first-turn model request.
      const created = { id: await ensureDraftSession() };
      if (!stillPreparing()) return;
      const paths = await uploadPending(created.id);
      if (!stillPreparing()) return;
      message = withAttachments(message, paths);
      beginPost();
      const result = await api.sendChat(created.id, message, true);
      if (!await acknowledge(created.id, result.turn_id)) return;
      uploadedDraftPaths.value = [];
      if (result.session) {
        detail.value = result.session;
        emit("updated", result.session);
      }
      if (result.turn_id) turnId.value = result.turn_id;
      emit("created", created.id);
      if (result.turn_id && props.sessionId === created.id) await pump(created.id, result.turn_id);
      return;
    }
    if (!props.sessionId) {
      beginPost();
      const started = await api.startSession(message, true);
      const id = started.session?.id || started.session_id || "";
      if (!await acknowledge(id, started.turn_id)) return;
      const newTurn = started.turn_id;
      if (!id) throw new Error(t("chat.createSessionFailed"));
      if (started.session) {
        detail.value = started.session;
        emit("updated", started.session);
      }
      emit("created", id);
      // The parent will switch the session id and load() will attach to the
      // active turn. Pumping here as well would append every chunk twice.
      if (newTurn && props.sessionId === id) await pump(id, newTurn);
      return;
    }
    const sid = props.sessionId;
    if (pendingFiles.value.length || uploadedDraftPaths.value.length) {
      message = withAttachments(message, await uploadPending(sid));
      if (!stillPreparing()) return;
      await refreshFiles();
    }
    if (!stillPreparing()) return;
    beginPost();
    const result = await api.sendChat(sid, message, true);
    if (!await acknowledge(sid, result.turn_id)) return;
    uploadedDraftPaths.value = [];
    if (result.turn_id) await pump(sid, result.turn_id);
  } catch (item) {
    if (!current()) return;
    if (epoch !== draftEpoch) { busy.value = false; status.value = ""; return; }
    // A dropped POST response does not mean the server rejected the message.
    if (attempt.posted && attempt.session && !(item as {status?: number})?.status) {
      try {
        const latest = await api.getSession(attempt.session, AbortSignal.timeout(2200));
        if (!current() || epoch !== draftEpoch) return;
        const accepted = latest.messages.some(m => m.seq > previousSeq && m.role === "user" && m.body.text === message);
        if (accepted) {
          uploadedDraftPaths.value = [];
          detail.value = mergeHistory(detail.value, latest);
          emit("updated", detail.value);
          if (latest.active_turn_id) await pump(attempt.session, latest.active_turn_id, latest.pending_permissions || []);
          else { busy.value = false; status.value = ""; }
          return;
        }
      } catch { /* Keep the draft available if acceptance cannot be verified. */ }
    }
    if (!current() || epoch !== draftEpoch) return;
    error.value = item instanceof Error ? item.message : t("chat.sendFailed");
    busy.value = false;
    status.value = "";
    if (!attempt.posted) return;
    if (!text.value) text.value = typed;
    const msgs = detail.value?.messages || [];
    const last = msgs[msgs.length - 1];
    if (last?.role === "user" && (last.body?.text || "") === message) {
      detail.value = { ...detail.value!, messages: msgs.slice(0, -1) };
    }
  }
}

async function applyCorrection(sup: {input_id: string; text: string; state: string}) {
  const sid = props.sessionId, id = turnId.value;
  if (!sid || !id || stopping.value || sup.state !== "queued" || text.value || supplementing.value) return;
  try {
    await api.cancelSupplement(sid, id, sup.input_id);
    if (sid !== props.sessionId) return;
    sup.state = "cancelled";
    if (turnId.value !== id || text.value || pendingFiles.value.length || uploadedDraftPaths.value.length) {
      text.value = [text.value, sup.text].filter(Boolean).join("\n");
      return;
    }
    text.value = sup.text;
    await stopAndRedirect();
  } catch (err) { error.value = err instanceof Error ? err.message : t("chat.cancelSupplementFailed"); }
}

async function stopAndRedirect() {
  const message = text.value.trim();
  if (!message || !props.sessionId || stopping.value) return;
  const sid = props.sessionId, epoch = draftEpoch;
  await stop();
  if (epoch !== draftEpoch || sid !== props.sessionId || stopping.value || busy.value) return;
  text.value = message;
  await send();
}

function summarizeToolTrace(trace: ToolStep[]): string {
  if (!trace || !trace.length) return "";
  const labels: string[] = [];
  for (const step of trace) {
    const lbl = toolLabel(step.name);
    if (lbl && !labels.includes(lbl)) labels.push(lbl);
    if (labels.length >= 3) break;
  }
  const suffix = labels.length
    ? t("chat.toolTraceSuffix", { items: `${labels.join(t("chat.listSeparator"))}${trace.length > labels.length ? t("chat.listEtc") : ""}` })
    : "";
  return t("chat.toolTraceSummary", { count: trace.length, suffix });
}

async function stop() {
  const sid = props.sessionId, id = turnId.value;
  if (stopping.value) return;
  const gen = pumpGen.value;
  if (sending) sending.cancelled = true;
  if (!sid) {
    leaveTurn();
    failed.value = { code: "stopped", message: t("chat.stopRequested") };
    return;
  }
  stopping.value = true;
  status.value = t("chat.stopping");
  permissions.value = [];
  let confirmed = false;
  try {
    if (id) {
      const signal = AbortSignal.timeout(2800);
      const result = await api.stopTurn(sid, id, signal);
      confirmed = result.running === false;
      while (!confirmed && !signal.aborted && gen === pumpGen.value && stopping.value) {
        await new Promise(resolve => setTimeout(resolve, 100));
        const latest = await api.getSession(sid, signal);
        confirmed = latest.active_turn_id !== id;
      }
    }
  } catch { /* The durable stream can still report the terminal state. */ }
  if (gen !== pumpGen.value || sid !== props.sessionId || !stopping.value) return;
  leaveTurn();
  failed.value = { code: "stopped", message: confirmed ? t("chat.errStopped") : t("chat.stopRequested") };
  const generation = pumpGen.value;
  try {
    const latest = await api.getSession(sid, AbortSignal.timeout(1500));
    if (generation === pumpGen.value && sid === props.sessionId && latest.active_turn_id !== id) {
      detail.value = mergeHistory(detail.value, latest); emit("updated", detail.value);
      if (latest.messages.at(-1)?.role === "assistant") resetLiveReply();
    }
  } catch { /* Preserve the last streamed text. */ }
}

async function continueTurn() {
  if (!props.sessionId || busy.value) return;
  failed.value = null;
  error.value = "";
  text.value = t("chat.continueFromProgressPrompt");
  await send();
}

async function retry() {
  if (!props.sessionId || busy.value) return;
  const messages = detail.value?.messages || [];
  let index = messages.length - 1;
  while (index >= 0 && messages[index].role !== "user") index--;
  if (index < 0) return;
  const original = messages[index];
  // Work relays may only retry through their revision-bound action, never as ordinary chat.
  if (original.body?.work_relay_id) return;
  const message = original.body?.text || "";
  failed.value = null;
  error.value = "";
  const epoch = draftEpoch;
  try {
    const rewound = await api.rewindSession(props.sessionId, original.seq);
    if (epoch !== draftEpoch) return;
    detail.value = rewound;
    emit("updated", detail.value);
  } catch (item) {
    if (epoch !== draftEpoch) return;
    error.value = item instanceof Error ? item.message : t("chat.retryFailed");
    return;
  }
  if (epoch !== draftEpoch) return;
  text.value = message;
  await send();
}

async function decide(requestId: string, decision: "allow" | "allow_session" | "allow_always" | "deny") {
  if (!props.sessionId) return;
  try {
    await api.resolvePermission(props.sessionId, requestId, decision);
    permissions.value = permissions.value.filter((item) => item.request_id !== requestId);
    delete questionDrafts.value[requestId];
    delete questionOthers.value[requestId];
    delete formDrafts.value[requestId];
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("chat.permissionSubmitFailed");
  }
}

function isQuestionCard(card: PermissionCard) {
  return isInteractiveQuestionCard(card);
}

function isFormCard(card: PermissionCard) {
  return isInteractiveFormCard(card);
}

async function preferFreeText(card: PermissionCard) {
  if (!props.sessionId) return;
  error.value = "";
  try {
    await api.resolvePermission(props.sessionId, card.request_id, "deny", undefined, { reason: "prefer_free_text" });
    permissions.value = permissions.value.filter((item) => item.request_id !== card.request_id);
    delete questionDrafts.value[card.request_id];
    delete questionOthers.value[card.request_id];
    delete formDrafts.value[card.request_id];
    nextTick(() => composerBox.value?.focus());
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("chat.permissionSubmitFailed");
  }
}


function ensureFormDraft(card: PermissionCard) {
  if (formDrafts.value[card.request_id]) return;
  const init: Record<string, string | number | boolean> = {};
  for (const field of card.fields || []) {
    if (field.default !== undefined) init[field.name] = field.default;
    else if (field.type === "checkbox") init[field.name] = false;
    else if (field.type === "select" && field.options?.length) init[field.name] = field.options[0].value;
    else init[field.name] = "";
  }
  formDrafts.value = { ...formDrafts.value, [card.request_id]: init };
}

function setFormValue(requestId: string, name: string, value: string | number | boolean) {
  const current = { ...(formDrafts.value[requestId] || {}) };
  current[name] = value;
  formDrafts.value = { ...formDrafts.value, [requestId]: current };
}

async function submitForm(card: PermissionCard) {
  if (!props.sessionId) return;
  ensureFormDraft(card);
  const values = { ...(formDrafts.value[card.request_id] || {}) };
  for (const field of card.fields || []) {
    if (!field.required) continue;
    const v = values[field.name];
    if (field.type === "checkbox") {
      if (!v) {
        error.value = t("chat.formCheckRequired", { label: field.label });
        return;
      }
    } else if (v === undefined || v === null || String(v).trim() === "") {
      error.value = t("chat.formFillRequired", { label: field.label });
      return;
    }
  }
  error.value = "";
  try {
    await api.resolvePermission(props.sessionId, card.request_id, "allow", { values });
    permissions.value = permissions.value.filter((item) => item.request_id !== card.request_id);
    delete formDrafts.value[card.request_id];
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("chat.formSubmitFailed");
  }
}

function selectOption(requestId: string, question: AskQuestion, label: string) {
  const current = { ...(questionDrafts.value[requestId] || {}) };
  if (question.multiSelect) {
    const list = Array.isArray(current[question.question]) ? [...(current[question.question] as string[])] : [];
    const idx = list.indexOf(label);
    if (idx >= 0) list.splice(idx, 1);
    else list.push(label);
    current[question.question] = list;
  } else {
    current[question.question] = label;
  }
  questionDrafts.value = { ...questionDrafts.value, [requestId]: current };
}

function isOptionSelected(requestId: string, question: AskQuestion, label: string): boolean {
  const val = questionDrafts.value[requestId]?.[question.question];
  if (Array.isArray(val)) return val.includes(label);
  return val === label;
}

function setOtherText(requestId: string, questionText: string, value: string) {
  const current = { ...(questionOthers.value[requestId] || {}) };
  current[questionText] = value;
  questionOthers.value = { ...questionOthers.value, [requestId]: current };
}

async function submitQuestion(card: PermissionCard) {
  if (!props.sessionId) return;
  const selected = questionDrafts.value[card.request_id] || {};
  const others = questionOthers.value[card.request_id] || {};
  const answers: Record<string, string | string[]> = {};
  for (const q of card.questions || []) {
    const val = selected[q.question];
    const other = (others[q.question] || "").trim();
    if (q.multiSelect) {
      const arr = Array.isArray(val) ? [...val] : [];
      if (other) arr.push(other);
      if (arr.length) answers[q.question] = arr;
    } else {
      const picked = typeof val === "string" && val ? val : "";
      if (picked && other) answers[q.question] = t("chat.answerWithOther", { picked, other });
      else if (picked || other) answers[q.question] = picked || other;
    }
  }
  if (!Object.keys(answers).length) {
    error.value = t("chat.questionRequired");
    return;
  }
  error.value = "";
  try {
    await api.resolvePermission(props.sessionId, card.request_id, "allow", { answers });
    permissions.value = permissions.value.filter((item) => item.request_id !== card.request_id);
    delete questionDrafts.value[card.request_id];
    delete questionOthers.value[card.request_id];
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("chat.questionSubmitFailed");
  }
}

function startRename() {
  if (!props.sessionId) return;
  if (renameLock && !renameLock.claim("header")) return;
  titleDraft.value = detail.value?.title || "";
  editingTitle.value = true;
}

async function saveTitle() {
  if (!editingTitle.value || !props.sessionId) return;
  const sid = props.sessionId;
  const title = titleDraft.value.trim();
  closeRename();
  if (!title || title === detail.value?.title) return;
  error.value = "";
  try {
    const saved = await api.renameSession(sid, title);
    if (sid !== props.sessionId || !detail.value) {
      emit("changed");
      return;
    }
    detail.value = withSessionTitle(detail.value, saved);
    emit("updated", detail.value);
  } catch (item) {
    if (sid === props.sessionId) error.value = item instanceof Error ? item.message : t("chat.renameFailed");
  }
}

async function removeSession() {
  if (!props.sessionId) return;
  confirmDeleteSession.value = false;
  moreOpen.value = false;
  error.value = "";
  try {
    await api.deleteSession(props.sessionId);
    emit("deleted");
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("chat.deleteSessionFailed");
  }
}

function onFiles(event: Event) {
  const input = event.target as HTMLInputElement;
  const picked = Array.from(input.files || []);
  input.value = "";
  addPending(picked);
}

watch(showBind, async open => {
  bindChoice.value = "";
  works.value = [];
  if (!open) return;
  const sid = props.sessionId;
  try {
    const result = await api.listWorks();
    if (props.sessionId === sid && showBind.value) works.value = result.works;
  } catch (e) {
    if (props.sessionId === sid) error.value = e instanceof Error ? e.message : t("chat.loadFailed");
  }
});

function workKey(item: WorkSummary) {
  return `${item.kind || ""}::${item.order_id || item.id || ""}`;
}

async function bindSelected() {
  if (!props.sessionId) return;
  const chosen = works.value.find((item) => workKey(item) === bindChoice.value);
  if (!chosen || !chosen.kind) return;
  const sid = props.sessionId;
  try {
    const bound = await api.bindWork(sid, chosen.kind, String(chosen.order_id || chosen.id || ""));
    if (sid !== props.sessionId) return;
    workSync++;
    detail.value = bound;
    emit("updated", detail.value);
    showBind.value = false;
  } catch (item) {
    if (sid === props.sessionId) error.value = item instanceof Error ? item.message : t("chat.bindWorkFailed");
  }
}


// ---- r7 conversation features ----
const missing = ref(false);
const scroller = ref<HTMLElement | null>(null);
const composerBox = ref<HTMLTextAreaElement | null>(null);
const follow = ref(true);
const showJump = ref(false);
const moreOpen = ref(false);
const toolsOpen = toolsOpenDefault();
const liveTools = ref<LiveToolItem[]>([]);
const showAllLiveTools = ref(false);
const liveToolWindow = computed(() => windowLiveTools(liveTools.value, showAllLiveTools.value));
const liveWorkLinks = ref<WorkLinkItem[]>([]);

const editingSeq = ref<number | null>(null);
const copiedSeq = ref<number | null>(null);
const pendingFiles = ref<File[]>([]);
const supplementing = ref(false);
let readingFiles = Promise.resolve(true);
const dragging = ref(false);
const highlight = ref("");
const locatedSeq = ref<number | null>(null);
const compacting = ref(false);
const renameLock = inject(chatRenameKey, null);
if (renameLock) watch(renameLock.sidebarTitle, saved => {
  if (!saved || !detail.value || saved.id !== props.sessionId) return;
  detail.value = withSessionTitle(detail.value, saved);
  emit("updated", detail.value);
});
const enterpriseTemplates = ref<CatalogueItem[]>([]);
const templateTotal = ref(0);
const openingGreeting = computed(() => {
  const card = detail.value?.work_card?.type === "opening" ? detail.value.work_card : undefined;
  if (!props.openingKind && !card) return "";
  const title = props.openingTemplate?.title || card?.title || props.openingKind || card?.kind || "";
  const fields = props.openingTemplate?.opening_fields || card?.opening_fields || [];
  const required = fields.filter(f => f.required).map(f => f.label || f.name).join(t("work.listSep"));
  const optional = fields.filter(f => !f.required).map(f => f.label || f.name).join(t("work.listSep"));
  return required ? t("work.opening.greetingRequired", { title, fields: required,
    optional: optional ? t("work.opening.greetingOptional", {fields: optional}) : "" }) : t("work.opening.greeting", {title});
});
const templateSearch = ref("");
let searchTimer: ReturnType<typeof setTimeout>;
let landingRequest = 0;
watch(templateSearch, () => {
  clearTimeout(searchTimer);
  landingRequest++;
  searchTimer = setTimeout(loadLandingContext, 180);
});
onUnmounted(() => { clearTimeout(searchTimer); landingRequest++; });
async function loadLandingContext() {
  if (props.sessionId || props.studio || props.connectorStudio || props.openingKind) return;
  const version = ++landingRequest;
  const q = templateSearch.value.trim();
  try {
    const tplRes = await request<{ templates: CatalogueItem[]; total: number }>(
      "/api/work/templates?summary=1&recent=1&limit=3&q=" + encodeURIComponent(q));
    if (version !== landingRequest) return;
    enterpriseTemplates.value = tplRes.templates || [];
    templateTotal.value = tplRes.total ?? enterpriseTemplates.value.length;
  } catch {
    // Non-fatal landing enhancement.
  }
}
watch(
  () => props.sessionId,
  (sid, prevSid) => {
    if (!sid && !props.studio) {
      if (prevSid) pendingModel.value = "";
      if (templateSearch.value) templateSearch.value = "";
      else void loadLandingContext();
    }
  },
  { immediate: true },
);
const lastAssistantTurn = computed(() => {
  const list = turns.value;
  for (let i = list.length - 1; i >= 0; i--) if (list[i].role === "assistant") return list[i];
  return null;
});
const lastAssistantSeq = computed(() => lastAssistantTurn.value?.seq ?? null);
const lastUserRelay = computed(() => {
  const list = detail.value?.messages || [];
  for (let i = list.length - 1; i >= 0; i--) if (list[i].role === "user") return list[i].body.work_relay_id;
});
const canContinueFailed = computed(() => {
  if (!failed.value) return false;
  if (failed.value.code === "budget") return true;
  if (!["timeout", "interrupted", "stopped"].includes(failed.value.code)) return false;
  const last = lastAssistantTurn.value;
  if (!last) return false;
  if ((last.body?.tool_trace?.length || 0) > 0) return true;
  return Boolean(displayMessageText(last));
});

function displayMessageText(item: ChatTurn): string {
  const raw = (item.body?.text || "").trim();
  if (!raw) return "";
  if (failed.value && !busy.value && item.role === "assistant" && item.seq === lastAssistantSeq.value) {
    // Saved turns can include the server's original notice even in an English UI.
    const label = failureLabels[failed.value.code];
    for (const notice of [failed.value.message.trim(), label && zh[label]]) {
      if (!notice) continue;
      if (raw === notice) return "";
      if (raw.endsWith("\n\n" + notice)) return raw.slice(0, -(notice.length + 2)).trim();
    }
  }
  return item.body?.text || "";
}

const historyWindow = ref(48);
const searchEnd = ref<number>();
const loadingOlder = ref(false);
const expandedTraces = ref(new Set<number>());
const windowEnd = computed(() => Math.min(searchEnd.value ?? turns.value.length, turns.value.length));
const hasEarlier = computed(() => windowEnd.value > historyWindow.value || detail.value?.has_older_messages);
function toggleTrace(seq: number, event: Event) {
  if ((event.currentTarget as HTMLDetailsElement).open) expandedTraces.value.add(seq);
  else expandedTraces.value.delete(seq);
}
async function loadEarlier() {
  const session = detail.value;
  const el = scroller.value;
  if (!session || !el || loadingOlder.value || !hasEarlier.value) return;
  loadingOlder.value = true;
  follow.value = false;
  try {
    const page = windowEnd.value <= historyWindow.value && session.has_older_messages && session.messages.length
      ? await api.olderMessages(session.id, session.messages[0].seq) : null;
    if (detail.value !== session) return;
    const anchor = el.querySelector<HTMLElement>('.message[id]');
    const top = anchor?.getBoundingClientRect().top;
    if (page) {
      session.messages = [...page.messages, ...session.messages];
      session.has_older_messages = page.has_older_messages;
    }
    historyWindow.value += 48;
    await nextTick();
    if (anchor?.isConnected && top != null) el.scrollTop += anchor.getBoundingClientRect().top - top;
  } catch (e) {
    if (detail.value === session) error.value = e instanceof Error ? e.message : t("chat.loadFailed");
  } finally { loadingOlder.value = false; }
}
const visibleTurns = computed(() =>
  turns.value.slice(Math.max(0, windowEnd.value - historyWindow.value), windowEnd.value).filter((item) => {
    if (item.role !== "user" && item.role !== "assistant" && item.role !== "system") return false;
    if (
      failed.value &&
      !busy.value &&
      item.role === "assistant" &&
      item.seq === lastAssistantSeq.value &&
      !displayMessageText(item) &&
      !(item.body?.tool_trace?.length)
    ) {
      return false;
    }
    return true;
  }),
);
// Resolve qualified subpaths only when a completed reply mentions that directory.
const replyTexts = computed(() => visibleTurns.value.filter(item =>
  item.role === "assistant" && !item.body.error_code && item.body.text && (!item.body.status || item.body.status === "done")
));
const nestedFiles = ref<WorkspaceFile[]>([]);
watch([files, replyTexts, busy], async (_, __, cleanup) => {
  nestedFiles.value = [];
  if (busy.value || !props.sessionId) return;
  const sid = props.sessionId;
  const text = replyTexts.value.map(m => m.body.text).join("\n").replaceAll("\\", "/");
  let stale = false;
  cleanup(() => { stale = true; });
  const queue = [...files.value];
  for (const dir of queue) {
    if (dir.kind !== "dir" || dir.shared || !text.includes(dir.path + "/") || ["shared", "uploads", "imports"].includes(dir.name || "")) continue;
    const page = await api.listFiles(sid, dir.path).catch(() => null);
    if (stale) return;
    if (page) queue.push(...page.files);
  }
  nestedFiles.value = queue.slice(files.value.length);
}, { immediate: true });
const linkedFiles = computed(() => {
  const result = new Map<number, WorkspaceFile[]>();
  if (busy.value || detail.value?.active_turn_id || detail.value?.id !== props.sessionId) return result;
  const list = [...files.value, ...nestedFiles.value];
  for (const m of replyTexts.value) result.set(m.seq, replyFiles(m.body.text!, list, props.sessionId));
  return result;
});
const usage = computed(() => detail.value?.usage || null);
const usageKnown = computed(() => usage.value?.context_tokens != null);
const usagePercent = computed(() => Math.round(((usage.value?.ratio as number) || 0) * 1000) / 10);
const workspaceLabel = computed(() => {
  const path = detail.value?.workspace || "";
  const parts = path.split("/").filter(Boolean);
  return parts.length > 3 ? `…/${parts.slice(-3).join("/")}` : path;
});

function onScroll() {
  const el = scroller.value;
  if (!el) return;
  const near = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  follow.value = near;
  showJump.value = !near || searchEnd.value != null;
  if (!near && el.scrollTop < 32 && hasEarlier.value) void loadEarlier();
}

let scrollRaf: number | null = null;
function cancelScrollRaf() {
  if (scrollRaf !== null && typeof cancelAnimationFrame === "function") {
    cancelAnimationFrame(scrollRaf);
  }
  scrollRaf = null;
}

function scrollToBottom() {
  searchEnd.value = undefined;
  if (scrollRaf !== null) return;
  const run = () => {
    scrollRaf = null;
    const el = scroller.value;
    if (el) el.scrollTop = el.scrollHeight;
    follow.value = true;
    showJump.value = false;
  };
  if (typeof requestAnimationFrame === "function") {
    scrollRaf = requestAnimationFrame(run);
  } else {
    void nextTick(run);
  }
}

watch(
  () => [streamText.value, turns.value.length, permissions.value.length, liveTools.value.length, failed.value],
  () => {
    if (follow.value) scrollToBottom();
  },
);

async function copyMessage(item: ChatTurn) {
  try {
    await navigator.clipboard.writeText(item.body?.text || "");
    copiedSeq.value = item.seq;
    setTimeout(() => {
      if (copiedSeq.value === item.seq) copiedSeq.value = null;
    }, 1500);
  } catch {
    error.value = t("chat.copyFailedManual");
  }
}

function editMessage(item: ChatTurn) {
  if (busy.value) return;
  editingSeq.value = item.seq;
  text.value = item.body?.text || "";
  nextTick(() => composerBox.value?.focus());
}

function cancelEdit() {
  editingSeq.value = null;
  text.value = "";
}

function durationLabel(ms?: number | null) {
  if (ms == null) return "";
  return ms < 1000 ? t("chat.durationMs", { ms }) : t("chat.durationSec", { sec: (ms / 1000).toFixed(1) });
}

function outputSummary(step: ToolStep) {
  const raw = step.error || step.output || "";
  const textValue = typeof raw === "string" ? raw : JSON.stringify(raw);
  return textValue.length > 400 ? `${textValue.slice(0, 400)}…` : textValue;
}

function stepState(step: ToolStep) {
  if (step.running) return t("chat.stepRunning");
  return step.ok === false ? t("chat.stepFailed") : t("chat.stepDone");
}

async function exportMarkdown() {
  const session = detail.value;
  if (!session) return;
  let messages = session.messages;
  if (session.has_older_messages) {
    try { messages = (await api.getSession(session.id, undefined, 0)).messages; }
    catch (e) { error.value = e instanceof Error ? e.message : t("chat.loadFailed"); return; }
    if (props.sessionId !== session.id) return;
  }
  const lines = [`# ${session.title || t("chat.title")}`, ""];
  for (const item of messages) {
    if (item.role === "system") continue;
    lines.push(item.role === "user" ? t("chat.exportRoleUser") : t("chat.exportRoleAssistant"), "");
    for (const step of item.body?.tool_trace || []) {
      const args = summarizeArgs(step.arguments || null);
      lines.push(
        t("chat.exportToolLine", {
          title: toolTitle(step.name),
          args: args ? t("chat.exportToolArgs", { args }) : "",
          state: stepState(step),
          duration: step.duration_ms != null ? ` · ${durationLabel(step.duration_ms)}` : "",
        }),
      );
    }
    if ((item.body?.tool_trace || []).length) lines.push("");
    lines.push(item.body?.text || "", "");
  }
  const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${(session.title || t("chat.title")).replace(/[\\/:*?"<>|]/g, "_").slice(0, 40)}.md`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const clearing = ref(false);
const filesWidth = ref(Number(localStorage.getItem("pulla.files.width")) || 400);

function startFilesResize(event: MouseEvent) {
  event.preventDefault();
  const startX = event.clientX;
  const startW = filesWidth.value;
  document.body.style.cursor = "col-resize";
  document.body.style.userSelect = "none";
  const onMove = (e: MouseEvent) => {
    filesWidth.value = Math.max(300, Math.min(800, startW + (startX - e.clientX)));
  };
  const onUp = () => {
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
    localStorage.setItem("pulla.files.width", String(Math.round(filesWidth.value)));
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
}

async function clearContextNow() {
  if (!props.sessionId || busy.value || clearing.value) return;
  clearing.value = true;
  error.value = "";
  try {
    const result = await api.clearContext(props.sessionId);
    detail.value = result.session;
    emit("updated", result.session);
    const msg = t("chat.contextCleared");
    status.value = msg;
    setTimeout(() => {
      if (status.value === msg) status.value = "";
    }, 3500);
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("chat.clearContextFailed");
  } finally {
    clearing.value = false;
  }
}

async function compactNow() {
  if (!props.sessionId || busy.value || compacting.value) return;
  compacting.value = true;
  busy.value = true;
  turnId.value = "";
  error.value = "";
  try {
    const result = await api.compactSession(props.sessionId);
    detail.value = result.session;
    emit("updated", result.session);
    const msg = t("chat.contextCompacted", { path: result.path });
    status.value = msg;
    setTimeout(() => {
      if (status.value === msg) status.value = "";
    }, 4000);
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("chat.compactFailed");
  } finally {
    compacting.value = false;
    busy.value = false;
    stopping.value = false;
  }
}

function fileIdentity(file: File): string {
  return `${relativeName(file)}::${file.size}::${file.lastModified}`;
}

function addPending(list: FileList | File[] | null | undefined) {
  if (!list) return false;
  const existingKeys = new Set(pendingFiles.value.map(fileIdentity));
  const arr = Array.from(list).filter((file) => {
    const key = fileIdentity(file);
    if (existingKeys.has(key)) return false;
    existingKeys.add(key);
    return true;
  });
  if (!arr.length) return true;
  if (pendingFiles.value.length + arr.length > 256) {
    error.value = t("chat.maxPendingFiles");
    return false;
  }
  pendingFiles.value = [...pendingFiles.value, ...arr];
  return true;
}

function removePending(index: number) {
  pendingFiles.value = pendingFiles.value.filter((_, i) => i !== index);
}

const composerDrafts = inject(composerDraftsKey, new Map());
const composerKey = computed(() => draftKey(getActor(), props.sessionId, detail.value, props.openingLaunchKey));
const uploadedDraftPaths = ref<string[]>([]);
let draftEpoch = 0;
let uploadingPending: Promise<string[]> | null = null;
function saveComposerDraft(key: string) {
  if (!key) return;
  if (text.value || pendingFiles.value.length || uploadedDraftPaths.value.length) {
    composerDrafts.set(key, { text: text.value, files: [...pendingFiles.value], uploaded: [...uploadedDraftPaths.value] });
  } else composerDrafts.delete(key);
}
// A newly materialized session inherits its own pending inputs, never a sibling's.
let promotion: { sid: string; key: string } | undefined;
watch(composerKey, (key, previous) => {
  if (previous) {
    saveComposerDraft(previous);
    // A pending upload for the old order is not a running turn on the new one.
    if (sending && !sending.posted) leaveTurn();
    if (props.sessionId && props.sessionId === draftModeSession) promotion = { sid: props.sessionId, key: previous };
  }
  draftEpoch++;
  uploadingPending = null;
  readingFiles = Promise.resolve(true);
  editingSeq.value = null;
  const source = key && promotion?.sid === props.sessionId ? promotion.key : key;
  const saved = composerDrafts.get(source);
  composerDrafts.delete(source);
  text.value = saved?.text || "";
  pendingFiles.value = saved?.files || [];
  uploadedDraftPaths.value = saved?.uploaded || [];
  if (key) {
    promotion = undefined;
    applyHandoff();
  }
}, { immediate: true, flush: "sync" });
onUnmounted(() => { draftEpoch++; saveComposerDraft(composerKey.value); });

function stageFiles(selection: Promise<File[]>) {
  const epoch = draftEpoch;
  const read = selection.then(files => {
    if (epoch !== draftEpoch) return false;
    return addPending(files);
  }).catch(e => {
    if (epoch === draftEpoch) error.value = e instanceof Error ? e.message : String(e);
    return false;
  });
  const batch = Promise.all([readingFiles, read]).then(([previous, ok]) => previous && ok);
  readingFiles = batch;
  // Cancel a send waiting on a failed read without poisoning the next attempt.
  void batch.then(() => { if (readingFiles === batch) readingFiles = Promise.resolve(true); });
}

function onDrop(event: DragEvent) {
  dragging.value = false;
  stageFiles(droppedFiles(event.dataTransfer));
}

function onPaste(event: ClipboardEvent) {
  const items = Array.from(event.clipboardData?.items || []);
  const images = items
    .filter((item) => item.kind === "file")
    .map((item) => item.getAsFile())
    .filter((file): file is File => Boolean(file))
    .map((file) => (file.name && file.name !== "image.png" ? file : new File([file], `${t("chat.screenshotPrefix")}-${Date.now()}.png`, { type: file.type || "image/png" })));
  if (images.length) {
    event.preventDefault();
    addPending(images);
  }
}

async function uploadPending(sessionId: string): Promise<string[]> {
  if (uploadingPending) return uploadingPending;
  const epoch = draftEpoch;
  const checkTarget = () => {
    if (epoch !== draftEpoch || (props.sessionId && props.sessionId !== sessionId)) {
      throw new DOMException("Upload target changed", "AbortError");
    }
  };
  const run = (async () => {
    if (!(await readingFiles)) throw new Error(t("chat.loadFailed"));
    checkTarget();
    const batch = [...pendingFiles.value];
    const names = [...uploadedDraftPaths.value];
    let done = 0;
    for (const file of batch) {
      if (batch.length > 1) {
        status.value = t("chat.uploadingFilesStatus", { done, total: batch.length });
      }
      const uploaded = await api.uploadFile(sessionId, file, `uploads/${relativeName(file)}`);
      checkTarget();
      names.push(uploaded.path);
      uploadedDraftPaths.value = [...names];
      pendingFiles.value = pendingFiles.value.filter((item) => item !== file);
      done++;
    }
    return names;
  })();
  uploadingPending = run;
  try {
    return await run;
  } finally {
    if (uploadingPending === run) uploadingPending = null;
  }
}

function withAttachments(message: string, paths: string[]) {
  if (!paths.length) return message;
  const images = paths.filter((path) => /\.(png|jpe?g|gif|webp)$/i.test(path));
  const note = paths.map((path) => `@${JSON.stringify(path)}`).join(" ");
  const hint = images.length ? t("chat.attachmentImageHint") : "";
  return `${message}\n\n${t("chat.attachmentPrefix", { note, hint })}`;
}

// Slash commands and @file references.
const menuIndex = ref(0);
const composerSkills = ref<{ name: string; title?: string; enabled?: boolean }[]>([]);
const mentionDismissed = ref(false);
let skillsLoadedAt = 0;
function loadComposerSkills(force = false) {
  const now = Date.now();
  if (!force && now - skillsLoadedAt < 5000) return;
  skillsLoadedAt = now;
  api.mySkills().then((res) => {
    composerSkills.value = (res.skills || []).filter((s: any) => s.enabled !== false).map((s: any) => ({ name: s.name, title: s.title }));
  }).catch(() => { /* optional for slash menu */ });
}
onMounted(() => loadComposerSkills(true));

const slashItems = computed(() => {
  const value = text.value;
  if (!value.startsWith("/") || value.includes("\n")) return [] as { key: string; label: string; hint: string }[];
  const q = value.slice(1).toLowerCase();
  const base = [
    { key: "/clear", label: "/clear", hint: t("chat.slashClearHint") },
    { key: "/compact", label: "/compact", hint: t("chat.slashCompactHint") },
    { key: "/export", label: "/export", hint: t("chat.slashExportHint") },
  ];
  const rawSkills = detail.value?.skills?.length ? detail.value.skills : composerSkills.value;
  const skills = (rawSkills || []).map((skill) => ({
    key: "/skill:" + skill.name,
    label: "/" + skill.name,
    hint: (skill.title && skill.title !== skill.name ? skill.title + " · " : "") + t("chat.slashSkillHint"),
  }));
  return [...base, ...skills].filter((item) => item.label.toLowerCase().includes(q) || item.key.includes(q)).slice(0, 8);
});
const mentionQuery = computed(() => {
  if (mentionDismissed.value) return null;
  const match = text.value.match(/(?:^|\s)@([^\s@]*)$/);
  return match ? match[1] : null;
});
type MentionCandidate = WorkspaceFile & { home?: boolean; fullPath?: string; mime?: string; name?: string };
const homeMentionFiles = ref<FileEntry[]>([]);
let homeMentionLoadedAt = 0;
function loadHomeMentions(force = false) {
  const now = Date.now();
  if (!force && now - homeMentionLoadedAt < 4000) return;
  homeMentionLoadedAt = now;
  fileApi.list("/pulla/home", { limit: 100 }).then((res) => {
    homeMentionFiles.value = (res.files || []).filter((f) => f.kind === "file");
  }).catch(() => { /* home mention optional if filesystem unavailable */ });
}
onMounted(() => loadHomeMentions(true));

const mentionItems = computed(() => {
  if (mentionQuery.value === null) return [] as MentionCandidate[];
  const q = mentionQuery.value.toLowerCase();
  const sessionItems: MentionCandidate[] = files.value.filter((f) => (f.path || "") && f.path !== "shared");
  const homeItems: MentionCandidate[] = homeMentionFiles.value
    .filter((f) => !sessionItems.some((s) => s.path === f.name))
    .map((f) => ({ path: f.name, kind: "file", size: f.size, modified: f.modified, etag: f.etag, home: true, fullPath: f.path, mime: f.mime } as unknown as MentionCandidate));
  return [...sessionItems, ...homeItems].filter((file) => (file.path || "").toLowerCase().includes(q)).slice(0, 8);
});

async function pickSlash(item: { key: string }) {
  menuIndex.value = 0;
  if (item.key === "/clear") {
    text.value = "";
    await clearContextNow();
    return;
  }
  if (item.key === "/compact") {
    text.value = "";
    await compactNow();
    return;
  }
  if (item.key === "/export") {
    text.value = "";
    exportMarkdown();
    return;
  }
  if (item.key.startsWith("/skill:")) {
    const name = item.key.slice(7);
    const pool = detail.value?.skills?.length ? detail.value.skills : composerSkills.value;
    const skill = pool.find((entry) => entry.name === name);
    text.value = t("chat.useSkillPrompt", { name: skill?.title || skill?.name || name });
    menuIndex.value = 0;
    nextTick(() => composerBox.value?.focus());
  }
}

async function readHomeFile(path: string, name: string, mime?: string) {
  const token = getToken();
  const headers = token ? { Authorization: `Bearer ${token}` } : undefined;
  const res = await fetch(fileApi.url([path], false), { headers, credentials: "same-origin" });
  if (!res.ok) throw new Error(`${t("chat.loadFailed")} · ${name}`);
  const blob = await res.blob();
  if (token !== getToken()) throw new Error(t("files.uploadAccountSwitched"));
  return [new File([blob], name, { type: mime || blob.type || "application/octet-stream" })];
}

function pickMention(file: MentionCandidate) {
  const fname = file.fullPath ? file.fullPath.split("/").pop() || file.path : file.path;
  text.value = text.value.replace(/@([^\s@]*)$/, `@${fname} `);
  menuIndex.value = 0;
  if (file.home && file.fullPath) stageFiles(readHomeFile(file.fullPath, fname, file.mime));
  nextTick(() => composerBox.value?.focus());
}

function isComposingKey(event: KeyboardEvent) {
  // Chinese IME uses Enter to confirm a candidate; keyCode 229 is the legacy signal.
  return event.isComposing || event.keyCode === 229;
}

function onComposerKey(event: KeyboardEvent) {
  if (isComposingKey(event)) return;
  const list = slashItems.value.length ? slashItems.value : mentionItems.value;
  if (list.length) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      menuIndex.value = (menuIndex.value + 1) % list.length;
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      menuIndex.value = (menuIndex.value - 1 + list.length) % list.length;
      return;
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (slashItems.value.length) pickSlash(slashItems.value[menuIndex.value]);
      else pickMention(mentionItems.value[menuIndex.value]);
      return;
    }
  }
  if (event.key === "Escape" && (slashItems.value.length || mentionQuery.value !== null)) {
    menuIndex.value = 0;
    event.preventDefault();
    if (slashItems.value.length) text.value = "";
    else mentionDismissed.value = true;
    return;
  }
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    void send();
  }
}

watch(text, (v) => {
  mentionDismissed.value = false;
  if (v.startsWith("/")) loadComposerSkills();
  if (mentionQuery.value !== null) loadHomeMentions();
});
watch(searchHit, hit => { if (hit) void applySearchHit(); });
async function applySearchHit() {
  const hit = searchHit.value, session = detail.value;
  if (!hit || session?.id !== hit.id || props.sessionId !== hit.id) return;
  if (session.has_older_messages) {
    // A result in the already open chat does not cause route navigation. Only
    // join the missing prefix; don't overwrite the active turn or work selection.
    try {
      const full = await api.getSession(hit.id, undefined, 0);
      if (searchHit.value !== hit || detail.value !== session) return;
      detail.value = mergeHistory(full, session);
    } catch (e) {
      if (searchHit.value === hit && detail.value === session) error.value = e instanceof Error ? e.message : t('chat.loadFailed');
      return;
    }
  }
  searchHit.value = null;
  highlight.value = hit.q;
  locatedSeq.value = null;
  searchEnd.value = undefined;
  const q = highlight.value.toLowerCase();
  const index = turns.value.findIndex((item) => (item.body?.text || "").toLowerCase().includes(q));
  if (index < 0) return;
  if (index + 24 < turns.value.length) searchEnd.value = index + 24;
  locatedSeq.value = turns.value[index].seq;
  follow.value = false;
  nextTick(() => document.getElementById(`msg-${locatedSeq.value}`)?.scrollIntoView({ block: "center" }));
}

function closeRename() {
  editingTitle.value = false;
  titleDraft.value = detail.value?.title || "";
  renameLock?.release("header");
}

function onDocMouseDown(event: MouseEvent) {
  const target = event.target as HTMLElement | null;
  if (moreOpen.value && !target?.closest(".chat-more")) {
    moreOpen.value = false;
    confirmDeleteSession.value = false;
  }
  if (contextOpen.value && !target?.closest(".context-trigger-wrap")) contextOpen.value = false;
  if (!editingTitle.value) return;
  if (target?.closest(".header-rename")) return;
  closeRename();
}

function onGlobalKeydown(event: KeyboardEvent) {
  if (event.key === "Escape" && moreOpen.value) {
    moreOpen.value = false;
    confirmDeleteSession.value = false;
    moreWrap.value?.querySelector<HTMLElement>(".header-more-btn")?.focus({ preventScroll: true });
  }
}

function toggleMore() {
  confirmDeleteSession.value = false;
  const next = !moreOpen.value;
  if (next) {
    const el = moreWrap.value;
    const pane = el?.closest(".chat-pane") as HTMLElement | null;
    if (el && pane) {
      const btnRect = el.getBoundingClientRect();
      const paneRect = pane.getBoundingClientRect();
      moreAlignLeft.value = btnRect.right - paneRect.left < 210;
    } else {
      moreAlignLeft.value = Boolean(props.studio);
    }
  }
  moreOpen.value = next;
}

function fromMore(action: () => void) {
  confirmDeleteSession.value = false;
  moreOpen.value = false;
  action();
}

const sessionSkills = computed(() => detail.value?.skills || []);
const isLanding = computed(
  () =>
    !props.sessionId &&
    !props.studio &&
    !props.connectorStudio &&
    !props.openingKind &&
    !turns.value.length &&
    !streamText.value &&
    !openingGreeting.value,
);

function applyHandoff() {
  if (!props.sessionId) return;
  const key = "pulla.handoff." + props.sessionId;
  try {
    const note = sessionStorage.getItem(key);
    if (note) {
      sessionStorage.removeItem(key);
      text.value = note;
      nextTick(() => composerBox.value?.focus());
    }
  } catch {}
}

watch(() => props.openingLaunchKey, (key, previous) => {
  if (key === previous || props.sessionId) return;
  // Choosing a template on the empty chat page continues the same draft.
  if (previous || draftModeSession) draftPermission = undefined;
  draftModeSession = ""; materializing = undefined;
  modeGeneration++; modeSaving.value = false; modeError.value = ""; void refreshMode();
});
watch(
  () => props.sessionId,
  (sid) => {
    leaveTurn();
    closeRename();
    draftPermission = undefined; materializing = undefined;
    const promoted = Boolean(sid && sid === draftModeSession);
    draftModeSession = "";
    modeGeneration++;
    modeSaving.value = false;
    modeError.value = "";
    if (!promoted) executionMode.value = null;
    void refreshMode();
    detail.value = null;
    previewPath.value = "";
    showFiles.value = false;
    showBind.value = false;
    resetLiveReply();
    permissions.value = [];
    liveProgress.value = null;
    interruptSummary.value = null;
    progressExpanded.value = false;
    clearTurnStarted();
    clearWorkSyncTimer();
    fileRefresher.cancel();
    filesDirty.value = false;
    editingSeq.value = null;
    moreOpen.value = false;
    contextOpen.value = false;
    sawBrowser.value = false;
    expandedTraces.value.clear();
    showToolTech.value = {};
    showLiveToolTech.value = false;
    highlight.value = "";
    locatedSeq.value = null;
    showJump.value = false;
    historyWindow.value = 48;
    searchEnd.value = undefined;
    load();
  },
);
onMounted(() => {
  void refreshMode();
  window.addEventListener("focus", refreshMode);
  window.addEventListener("focus", refreshVisibleWork);
  document.addEventListener("visibilitychange", refreshVisibleWork);
  window.addEventListener("storage", executionStorage);
  modeRefreshTimer = setInterval(() => {
    if (!document.hidden && executionMode.value?.effective_permission_level === "full_auto") void refreshMode();
  }, 10000);
  load();
  document.addEventListener("mousedown", onDocMouseDown);
  window.addEventListener("keydown", onGlobalKeydown);
});
onUnmounted(() => {
  modeGeneration++;
  clearInterval(modeRefreshTimer);
  clearTurnStarted();
  clearWorkSyncTimer();
  fileRefresher.cancel();
  streamBuffer.reset();
  cancelScrollRaf();
  window.removeEventListener("focus", refreshMode);
  window.removeEventListener("focus", refreshVisibleWork);
  document.removeEventListener("visibilitychange", refreshVisibleWork);
  window.removeEventListener("storage", executionStorage);
  leaveTurn();
  document.removeEventListener("mousedown", onDocMouseDown);
  window.removeEventListener("keydown", onGlobalKeydown);
  renameLock?.release("header");
});
</script>

<template>
  <section class="pane chat-pane" :class="{ 'with-files': sessionId && showFiles && !missing, 'is-studio': studio, 'is-landing': isLanding }" @dragover.prevent="dragging = true" @dragleave.self="dragging = false" @drop.prevent="onDrop">
    <div v-if="missing" class="missing-state">
      <h2>{{ t("chat.missingTitle") }}</h2>
      <p class="muted">{{ t("chat.missingDesc") }}</p>
      <div class="toolbar">
        <RouterLink v-if="connectorStudio" class="btn" to="/admin/connectors">{{ t("connector.author.back") }}</RouterLink>
        <RouterLink v-else-if="studio" class="btn" to="/admin/templates">{{ t("chat.backToTemplates") }}</RouterLink>
        <RouterLink v-else class="btn" to="/chat">{{ t("chat.backToList") }}</RouterLink>
        <RouterLink v-if="!studio" class="btn primary" to="/chat/new">{{ t("chat.createNewChat") }}</RouterLink>
      </div>
    </div>
    <template v-else>
    <header class="chat-header">
      <slot name="studio-head" />
      <div class="pane-head">
        <div v-if="editingTitle" class="header-rename rename-box">
          <input
            v-model="titleDraft"
            class="title-edit title"
            :aria-label="t('chat.titleAria')"
            v-select-title
            @keydown.enter="!$event.isComposing && saveTitle()"
            @keydown.escape="!$event.isComposing && closeRename()"
          />
          <button class="btn primary" type="button" @click="saveTitle">{{ t("chat.confirm") }}</button>
          <button class="btn ghost" type="button" @click="closeRename">{{ t("chat.cancel") }}</button>
        </div>
        <h2 v-else-if="!studio && !isLanding" class="title" :title="isDraft ? t('chat.newChat') : (detail?.title || t('chat.sessionFallback'))" @dblclick="startRename">{{ isDraft ? t("chat.newChat") : (detail?.title || t("chat.sessionFallback")) }}</h2>
        <span v-else-if="isLanding" class="landing-head-spacer" aria-hidden="true" />
        <button
          v-if="!sessionId"
          class="btn ghost header-action-btn"
          type="button"
          :title="t('chat.workbench')"
          :aria-label="t('chat.workbench')"
          @click="emit('workbench')"
        >
          <NavIcon name="workbench" :size="15" />
          <span class="btn-label">{{ t("chat.workbench") }}</span>
        </button>
        <div v-else class="chat-toolbar">
          <button
            class="btn ghost header-action-btn"
            type="button"
            :class="{ on: showFiles }"
            :aria-pressed="showFiles"
            :title="t('chat.filesBtnTitle')"
            :aria-label="t('chat.filesBtn')"
            @click="toggleFiles"
          >
            <NavIcon name="files" :size="15" />
            <span class="btn-label">{{ t("chat.filesBtn") }}</span>
            <span v-if="files.length" class="header-count">{{ files.length }}</span>
          </button>
          <div ref="moreWrap" class="chat-more">
            <button
              class="btn ghost icon-btn header-more-btn"
              type="button"
              :class="{ on: moreOpen }"
              :aria-expanded="moreOpen"
              :aria-label="t('chat.more')"
              :title="t('chat.more')"
              aria-haspopup="menu"
              @click="toggleMore"
            >
              <NavIcon name="more" :size="16" />
            </button>
            <div v-if="moreOpen" class="chat-more-menu" :class="{ 'align-left': moreAlignLeft }" role="menu">
              <button v-if="!studio && !detail?.work" type="button" role="menuitem" @click="fromMore(() => { showBind = true; showFiles = false; })">{{ t("chat.linkWork") }}</button>
              <button v-else-if="!studio" type="button" role="menuitem" disabled>{{ t("chat.workLinked") }}</button>
              <MakeSkillButton v-if="!connectorStudio" :session-id="sessionId" />
              <button v-if="!connectorStudio" type="button" role="menuitem" @click="fromMore(() => emit('workbench'))">{{ t("chat.workbench") }}</button>
              <button type="button" role="menuitem" :disabled="!detail?.browser?.available" :title="detail?.browser?.available ? t('chat.browserOpenTitle') : t('chat.browserUnavailableTitle')" @click="fromMore(() => emit('browser'))">{{ t("chat.viewBrowser") }}</button>
              <button type="button" role="menuitem" :disabled="busy || compacting" @click="fromMore(compactNow)">{{ t("chat.compactContext") }}</button>
              <button type="button" role="menuitem" :disabled="busy || clearing" @click="fromMore(clearContextNow)">{{ t("chat.clearContext") }}</button>
              <button type="button" role="menuitem" :disabled="!turns.length" @click="fromMore(exportMarkdown)">{{ t("chat.exportMarkdown") }}</button>
              <button v-if="!studio" type="button" role="menuitem" @click="fromMore(startRename)">{{ t("chat.rename") }}</button>
              <button
                v-if="!studio"
                type="button"
                role="menuitem"
                class="danger"
                @click="moreOpen = false; confirmDeleteSession = true"
              >
                {{ t("chat.deleteChat") }}
              </button>
            </div>
          </div>
        </div>
      </div>
    </header>
    <div v-if="detail?.model_configured === false" class="model-warn-bar" role="status">
      <span>{{ t("chat.noModelHint") }}</span>
      <RouterLink class="model-warn-link" to="/me/settings?tab=model">{{ t("work.opening.configureModelLink") }}</RouterLink>
    </div>
    <div v-if="executionMode?.effective_permission_level === 'full_auto'" class="execution-banner" role="status">
      <span class="execution-banner-text" :title="t('chat.mode.banner')"><NavIcon name="zap" :size="13" /><span>{{ t("chat.mode.banner") }}</span></span>
      <button type="button" :disabled="modeSaving" @click="changeMode('default')">{{ t("chat.mode.standardNow") }}</button>
      <span v-if="modeError" role="alert">{{ modeError }}</span>
    </div>
    <section v-if="sessionId && showBind && !detail?.work" class="workspace">
      <div class="workspace-head">
        <strong>{{ t("chat.linkWorkTitle") }}</strong>
        <button class="btn ghost" type="button" @click="showBind = false">{{ t("chat.collapse") }}</button>
      </div>
      <p v-if="!works.length" class="muted">{{ t("chat.noLinkableWorks") }}</p>
      <div v-else class="bind-row">
        <select v-model="bindChoice">
          <option value="">{{ t("chat.selectWorkPlaceholder") }}</option>
          <option v-for="item in works" :key="workKey(item)" :value="workKey(item)">
            {{ item.intent || item.title || t("chat.untitledWork") }}
          </option>
        </select>
        <button class="btn" type="button" :disabled="!bindChoice" @click="bindSelected">{{ t("chat.linkBtn") }}</button>
      </div>
    </section>
    <div class="chat-body">
    <div ref="scroller" class="scroll" @scroll="onScroll">
      <button v-if="hasEarlier" class="btn ghost compact" type="button" :disabled="loadingOlder" @click="loadEarlier">
        {{ t(loadingOlder ? 'chat.loading' : 'chat.loadEarlier') }}
      </button>
      <div v-if="openingGreeting" class="message assistant opening-greeting">
        <MarkdownText :source="openingGreeting" />
      </div>
      <div v-else-if="!turns.length && !streamText" class="empty">
        <template v-if="connectorStudio">
          <strong>{{ t("connector.author.empty") }}</strong>
          <p v-if="executionMode && executionMode.effective_permission_level !== 'full_auto'" class="muted">
            {{ t(('chat.mode.' + executionMode.effective_permission_level) as 'chat.mode.default') }} ·
            {{ t(('chat.mode.hint.' + executionMode.effective_permission_level) as 'chat.mode.hint.default') }}
          </p>
          <p class="muted">{{ t("connector.author.emptyDesc") }}</p>
        </template>
        <template v-else-if="studio"><strong>{{ t("chat.studioEmptyTitle") }}</strong><p>{{ t("chat.studioEmptyDesc") }}</p></template>
        <template v-else-if="sessionId">{{ t("chat.continuePrompt") }}</template>
        <template v-else>
          <div class="landing-hero-head">
            <BrandMark tone="light" :size="20" />
            <h2 class="landing-title">{{ t("chat.landingTitle") }}</h2>
          </div>
        </template>
      </div>
      <div
        v-for="item in visibleTurns"
        :id="`msg-${item.seq}`"
        :key="item.seq"
        class="message"
        :class="[isWorkRelayMessage(item) ? 'relay-event' : item.role, { located: locatedSeq === item.seq, editing: editingSeq === item.seq }]"
      >
        <div v-if="isWorkRelayMessage(item)" class="relay-event-bar" role="status">
          <span class="relay-event-check" aria-hidden="true">✓</span>
          <span>{{ displayMessageText(item) }}</span>
        </div>
        <template v-else>
          <details v-if="item.role === 'assistant' && item.body.tool_trace?.length" class="tool-timeline" @toggle="toggleTrace(item.seq, $event)">
            <summary>{{ summarizeToolTrace(item.body.tool_trace) }}</summary>
            <template v-if="expandedTraces.has(item.seq)">
              <div class="tool-tech-bar">
                <button type="button" class="link-btn" @click="showToolTech[item.seq] = !showToolTech[item.seq]">
                  {{ showToolTech[item.seq] ? t("chat.toolHideTechDetails") : t("chat.toolTechDetails") }}
                </button>
              </div>
              <ol v-if="!showToolTech[item.seq]" class="tool-simple-list">
                <li v-for="(step, index) in item.body.tool_trace" :key="index" :class="{ failed: step.ok === false }">
                  <strong>{{ toolTitle(step.name) }}</strong>
                  <span v-if="friendlyToolArgs(step.arguments || null, false)" class="muted"> · {{ friendlyToolArgs(step.arguments || null, false) }}</span>
                  <span v-if="step.ok === false" class="step-state"> · {{ stepState(step) }}</span>
                </li>
              </ol>
              <ol v-else>
                <li v-for="(step, index) in item.body.tool_trace" :key="index" :class="{ failed: step.ok === false }">
                  <details>
                    <summary>
                      <strong>{{ toolTitle(step.name) }}</strong>
                      <code class="tool-raw-name">{{ String(step.name || "").split("__").pop() }}</code>
                      <span v-if="friendlyToolArgs(step.arguments || null, true)" class="muted"> · {{ friendlyToolArgs(step.arguments || null, true) }}</span>
                      <span class="step-state"> · {{ stepState(step) }}<template v-if="step.duration_ms != null"> · {{ durationLabel(step.duration_ms) }}</template></span>
                    </summary>
                    <pre v-if="outputSummary(step)" class="step-output">{{ outputSummary(step) }}</pre>
                    <p v-else class="muted">{{ t("chat.noOutput") }}</p>
                  </details>
                </li>
              </ol>
            </template>
          </details>
          <p v-if="item.role === 'system'" class="muted system-note">{{ item.body.text || t("chat.contextCompactedShort") }}</p>
          <MarkdownText v-else-if="displayMessageText(item)" :source="displayMessageText(item)" :highlight="highlight" />
          <div v-if="linkedFiles.get(item.seq)?.length" class="reply-files">
            <span v-for="file in linkedFiles.get(item.seq)" :key="file.path" class="reply-file">
              <button class="link-btn" type="button" :title="t('files.preview')" @click="previewReplyFile(file.path)">{{ file.path }}</button>
              <small>{{ t('chat.currentFile') }} · {{ sizeLabel(file.size || 0) }}<template v-if="file.modified"> · {{ formatTime(new Date(file.modified * 1000).toISOString(), undefined, true) }}</template></small>
              <button class="link-btn" type="button" @click="downloadReplyFile(file)">{{ t('files.download') }}</button>
            </span>
          </div>
          <WorkLinks v-if="item.role === 'assistant' && item.body.work_links?.length" :links="item.body.work_links" />
          <div v-if="item.role !== 'system' && displayMessageText(item)" class="message-actions">
            <button type="button" class="link-btn" @click="copyMessage(item)">{{ copiedSeq === item.seq ? t("chat.copied") : t("chat.copy") }}</button>
            <button v-if="item.role === 'user' && !item.body.work_relay_id && !busy" type="button" class="link-btn" :title="t('chat.editMessageTitle')" @click="editMessage(item)">{{ t("chat.edit") }}</button>
            <button v-if="item.role === 'assistant' && item.seq === lastAssistantSeq && !lastUserRelay && !busy" type="button" class="link-btn" @click="retry">{{ t("chat.regenerate") }}</button>
          </div>
        </template>
      </div>
      <button v-if="searchEnd != null" class="btn ghost compact" type="button" @click="scrollToBottom">
        {{ t('chat.jumpToBottom') }}
      </button>
      <div v-if="relayUnknown" role="alert" class="work-response">
        {{ t("work.relayUnknown") }}
        <button class="btn compact" @click="syncWork().then(() => relayUnknown = false)">{{ t("work.checkStatus") }}</button>
      </div>
      <div v-else-if="workRelay && !['done','running'].includes(workRelay.status)" class="work-response" role="status" tabindex="-1" data-work-response="relay">
        <strong v-if="workRelay.relay_id.startsWith('continue:')">{{ t("work.continueRequest", { revision: workRelay.revision }) }}</strong>
        <strong v-else>{{ t(workRelay.relay_id.endsWith(":redo") ? "work.redone" : "work.operationSaved", { revision: workRelay.revision }) }}</strong>
        <span>{{ t(workRelay.status === "pending" ? "work.relayPending" : workRelay.status === "unknown" ? "work.relayUnknown" : "work.relayStopped") }}</span>
        <details><summary>{{ t("work.relayInstruction") }}</summary>{{ workRelay.instruction }}</details>
        <button v-if="workRelay.status !== 'unknown'" class="btn compact" type="button" :disabled="actionBusy || busy"
          @click="relayWork(workRelay.instruction, workRelay.relay_id, workRelay.turn_id, true)">{{ t("work.retryRelay") }}</button>
          <p v-if="detail?.work?.external_unadopted_count" class="muted">{{ t("work.stage.pending") }}</p>
      </div>
      <div v-if="suggestion" class="work-response" tabindex="-1" data-work-response="suggestion" :key="suggestion.id">
        <strong>{{ suggestion.subject }} · #{{ suggestion.revision }}</strong>
        <p v-if="suggestion.result" role="status">
          {{ t(`work.suggestion.${suggestion.result}` as const) }}<span v-if="suggestion.current_revision"> · #{{ suggestion.current_revision }}</span>
        </p>
        <template v-else>
          <p>{{ suggestion.action === "finish" ? t("work.suggestFinish", { step: suggestion.label ?? "", removed: suggestion.removed?.join(t("work.listSep")) ?? "" })
            : t("work.suggestShare", { recipient: suggestion.recipient ?? "" }) }}</p>
          <small v-if="suggestion.reason">{{ suggestion.reason }}</small>
          <div class="suggestion-buttons">
            <button class="btn primary" :disabled="busy || actionBusy" @click="resolveSuggestion(true)">
              {{ t(suggestion.action === "finish" ? "work.acceptFinish" : "work.acceptShare") }}
            </button>
            <button class="btn ghost" :disabled="actionBusy" @click="resolveSuggestion(false)">{{ t("work.cancel") }}</button>
          </div>
        </template>
      </div>
      <OpeningCard
        :running="busy || actionBusy || !!detail?.active_turn_id"
        v-if="!openingInPanel && detail?.work_card?.type==='opening'"
        :sid="sessionId"
        :card="detail.work_card"
        :model-configured="detail.model_configured"
        @changed="(msg) => (msg ? relayWork(msg) : syncWork())"
        @cancel="(msg) => (msg ? relayWork(msg) : syncWork())"
      />
      <p v-for="(message, key) in credentialFeedback" :key="key" class="muted" role="status">{{ message }}</p>
      <CredentialSlotCard v-for="card in credentialCards" :key="card.id" :session-id="sessionId" :card="card"
        @saved="credentialDone(card, $event)" @dismiss="credentialDone(card)" />
      <section
        v-if="skipCard"
        class="permission-card"
        role="region"
        :aria-label="t('chat.skipCardTitle', { label: skipCardStepLabel })"
      >
        <div class="permission-head">
          <strong>{{ t("chat.skipCardTitle", { label: skipCardStepLabel }) }}</strong>
        </div>
        <p v-if="skipCard.required_step" class="skip-required-banner">
          {{ t("chat.skipCardRequiredNotice") }}
        </p>
        <label v-if="skipCard.required_step" class="field" style="margin: 6px 0 10px">
          <span style="font-size: 12px; color: var(--muted)">{{ t("chat.skipCardReasonLabel") }}</span>
          <input v-model="skipCardReason" :placeholder="t('chat.skipCardReasonPlaceholder')" />
        </label>
        <p v-else-if="skipCard.reason" style="margin: 6px 0 10px; font-size: 13px; line-height: 1.55; white-space: pre-wrap">
          {{ skipCard.reason }}
        </p>
        <div class="permission-actions">
          <button
            type="button"
            class="btn primary compact"
            :disabled="actionBusy || busy || (skipCard.required_step && !skipCardReason.trim())"
            @click="approveSkipCard"
          >
            {{ t("chat.skipCardConfirm", { label: skipCardStepLabel }) }}
          </button>
          <button
            type="button"
            class="btn ghost compact"
            :disabled="actionBusy || busy"
            @click="cancelSkipCard"
          >
            {{ t("chat.skipCardCancel") }}
          </button>
        </div>
      </section>
      <section
        v-if="detail?.work_card?.type === 'template_design'"
        class="permission-card"
        role="region"
        :aria-label="t('chat.templateDesignAria')"
      >
        <div class="permission-head">
          <strong>{{ t("chat.templateDesignHeading", { title: detail.work_card.title || t("chat.newTemplateTitle") }) }}</strong>
          <span class="tag">{{ t("chat.adminDirectTag") }}</span>
        </div>
        <p v-if="detail.work_card.brief" style="margin: 6px 0 8px; font-size: 13px; line-height: 1.55; white-space: pre-wrap">
          {{ detail.work_card.brief }}
        </p>
        <p class="muted" style="margin: 0 0 10px; font-size: 12px">
          {{ t("chat.templateDesignDesc") }}
        </p>
        <div class="permission-actions">
          <button
            type="button"
            class="btn primary compact"
            :disabled="enteringStudio"
            @click="enterTemplateStudio"
          >
            {{ enteringStudio ? t("chat.enteringStudio") : t("chat.enterStudioBtn") }}
          </button>
          <button
            type="button"
            class="btn ghost compact"
            :disabled="enteringStudio"
            @click="dismissTemplateDesignCard"
          >
            {{ t("chat.stayInChat") }}
          </button>
        </div>
      </section>
      <div v-if="!replySaved && (liveTools.length || streamText || liveWorkLinks.length)" class="message assistant">
        <details v-if="liveTools.length" class="tool-timeline" open>
          <summary>{{ t("chat.usingToolsCount", { count: liveTools.length }) }}</summary>
          <div v-if="liveToolWindow.hiddenCount > 0" class="tool-window-toggle">
            <button type="button" class="link-btn" @click="showAllLiveTools = true">
              {{
                liveToolWindow.hiddenFailedCount > 0
                  ? t("chat.showEarlierToolsFailed", { count: liveToolWindow.hiddenCount, failed: liveToolWindow.hiddenFailedCount })
                  : t("chat.showEarlierTools", { count: liveToolWindow.hiddenCount })
              }}
            </button>
          </div>
          <div v-else-if="showAllLiveTools && liveTools.length > LIVE_TOOLS_COLLAPSE_THRESHOLD" class="tool-window-toggle">
            <button type="button" class="link-btn" @click="showAllLiveTools = false">
              {{ t("chat.collapseEarlierTools") }}
            </button>
          </div>
          <div class="tool-tech-bar">
            <button type="button" class="link-btn" @click="showLiveToolTech = !showLiveToolTech">
              {{ showLiveToolTech ? t("chat.toolHideTechDetails") : t("chat.toolTechDetails") }}
            </button>
          </div>
          <ol>
            <li v-for="step in liveToolWindow.visible" :key="step.stepNumber" :value="step.stepNumber" :class="{ failed: step.ok === false }">
              <strong>{{ step.title }}</strong>
              <code v-if="showLiveToolTech" class="tool-raw-name">{{ String(step.name || "").split("__").pop() }}</code>
              <span v-if="friendlyToolArgs(step.arguments || null, showLiveToolTech)" class="muted"> · {{ friendlyToolArgs(step.arguments || null, showLiveToolTech) }}</span>
              <span v-if="showLiveToolTech || step.running || step.ok === false" class="step-state"> · {{ stepState(step) }}<template v-if="showLiveToolTech && step.duration_ms != null"> · {{ durationLabel(step.duration_ms) }}</template></span>
            </li>
          </ol>
        </details>
        <MarkdownText v-if="streamText" :source="streamText" />
        <WorkLinks v-if="liveWorkLinks.length" :links="liveWorkLinks" />
      </div>
      <div v-if="liveTasks.length" class="tool-timeline" style="margin: 8px 0">
        <div class="muted" style="font-size: 12px; margin-bottom: 4px">{{ t("chat.bgTasksCount", { count: liveTasks.length }) }}</div>
        <ol>
          <li v-for="task in liveTasks" :key="task.task_id">
            <strong>{{ task.title || task.task_id }}</strong>
            <span class="muted"> · {{ taskStatusLabel(task.status) }}</span>
            <span v-if="task.summary" class="muted"> · {{ task.summary }}</span>
            <button v-if="!isTaskTerminal(task.status)" type="button" class="link-btn" style="margin-left: 8px" @click="stopBgTask(task.task_id)">{{ t("chat.stopTask") }}</button>
          </li>
        </ol>
      </div>
      <div v-if="visibleSupplements.length" class="muted" style="font-size: 12px; margin: 4px 0; display: flex; flex-wrap: wrap; gap: 8px">
        <span v-for="sup in visibleSupplements" :key="sup.input_id" class="tag">
          <template v-if="sup.source === 'work_relay'">{{ sup.text }}</template>
          <template v-else>{{ t("chat.supplementChip", { text: sup.text.slice(0, 18) + (sup.text.length > 18 ? "…" : "") }) }}</template>
          {{ sup.state === "delivered" ? t("chat.supplementDelivered") : sup.state === "rejected" ? t("chat.supplementRejected") : sup.state === "cancelled" ? t("chat.supplementCancelled") : t("chat.supplementQueued") }}
          <button v-if="sup.source !== 'work_relay' && sup.state === 'queued' && !text && !pendingFiles.length && !uploadedDraftPaths.length" class="link-btn" type="button"
            :disabled="stopping || supplementing" @click="applyCorrection(sup)">{{ t("chat.stopAndRedirect") }}</button>
          <button v-if="sup.source !== 'work_relay' && sup.state === 'queued'" class="link-btn" @click="cancelSupplement(sup.input_id)">{{ t("chat.cancelChip") }}</button>
        </span>
      </div>
      <div v-for="um in liveTurnUserMessages" :key="um.id" class="message user">
        <MarkdownText :source="um.text" />
      </div>
      <div v-if="busy || status" class="turn-progress-card" role="status">
        <div class="tp-row">
          <span class="tp-spinner" aria-hidden="true" />
          <span class="tp-action">{{ permissions.length ? t("chat.waitingConfirmStatus") : (liveProgress?.action || status) }}</span>
          <TurnElapsed :started-at="turnStartedAt" />
          <span v-if="liveProgress?.retry_reason" class="tp-pill retry">{{ liveProgress.retry_reason }}</span>
          <button
            v-if="(liveProgress?.produced_files?.length || 0) > 3"
            type="button"
            class="link-btn tp-toggle"
            @click="progressExpanded = !progressExpanded"
          >
            {{ progressExpanded ? t("chat.progress.hideDetails") : t("chat.progress.showDetails") }}
          </button>
        </div>
        <div v-if="activeExternalBadge || liveProgress?.produced_files?.length" class="tp-meta">
          <span v-if="activeExternalBadge" class="tp-pill" :class="'ext-' + activeExternalBadge.cls">{{ activeExternalBadge.text }}</span>
          <template v-if="liveProgress?.produced_files?.length">
            <span class="tp-files-label">{{ t("chat.progress.producedFiles") }}</span>
            <span v-if="busy" class="tp-producing-tag">{{ t("chat.progress.producingTag") }}</span>
            <span
              v-for="fn in (progressExpanded ? liveProgress.produced_files : liveProgress.produced_files.slice(0, 3))"
              :key="fn"
              class="tp-file-chip"
            >{{ cleanDisplayPath(fn) }}</span>
            <span v-if="!progressExpanded && liveProgress.produced_files.length > 3" class="tp-more">
              +{{ liveProgress.produced_files.length - 3 }}
            </span>
          </template>
        </div>
      </div>
      <p v-if="busy && workQuestionResult" role="status" class="muted system-note">{{ workQuestionResult }}</p>
      <div v-for="card in permissions" :key="card.request_id" class="permission-card" role="alertdialog" :aria-label="isQuestionCard(card) ? t('chat.questionCardAria') : isFormCard(card) ? (card.title || t('chat.formCardAria')) : t('chat.confirmToolAria', { tool: toolTitle(card.tool) })">
        <template v-if="isQuestionCard(card)">
          <div class="permission-head">
            <strong>{{ t("chat.questionCardTitle") }}</strong>
            <button
              class="btn ghost compact card-close-btn"
              type="button"
              :aria-label="t('chat.closeFormAria')"
              :title="t('chat.preferFreeTextBtn')"
              @click="preferFreeText(card)"
            ><NavIcon name="close" :size="14" /></button>
          </div>
          <div v-for="q in card.questions" :key="q.question" class="ask-q-block">
            <div class="ask-q-title">
              <span v-if="q.header" class="tag" style="margin-right: 6px">{{ q.header }}</span>
              <span>{{ q.question }}</span>
              <span v-if="q.multiSelect" class="muted" style="margin-left: 6px; font-size: 12px">{{ t("chat.multiSelectHint") }}</span>
            </div>
            <div class="ask-q-options">
              <button
                v-for="opt in q.options"
                :key="opt.label"
                type="button"
                class="ask-q-opt"
                :class="{ on: isOptionSelected(card.request_id, q, opt.label) }"
                @click="selectOption(card.request_id, q, opt.label)"
              >
                <strong>{{ opt.label }}</strong>
                <span v-if="opt.description" class="muted">{{ opt.description }}</span>
              </button>
            </div>
            <input
              type="text"
              class="ask-q-other"
              :value="questionOthers[card.request_id]?.[q.question] || ''"
              :placeholder="t('chat.otherInputPlaceholder')"
              @input="setOtherText(card.request_id, q.question, ($event.target as HTMLInputElement).value)"
            />
          </div>
          <div class="composer-row wrap">
            <button class="btn primary" type="button" @click="submitQuestion(card)">{{ t("chat.submitAnswer") }}</button>
            <button class="btn soft" type="button" @click="preferFreeText(card)">{{ t("chat.preferFreeTextBtn") }}</button>
            <button class="btn ghost" type="button" @click="decide(card.request_id, 'deny')">{{ t("chat.skip") }}</button>
          </div>
        </template>
        <template v-else-if="isFormCard(card)">
          <div class="permission-head">
            <strong>{{ card.title || t("chat.formDefaultTitle") }}</strong>
            <button
              class="btn ghost compact card-close-btn"
              type="button"
              :aria-label="t('chat.closeFormAria')"
              :title="t('chat.preferFreeTextBtn')"
              @click="preferFreeText(card)"
            ><NavIcon name="close" :size="14" /></button>
          </div>
          <p v-if="card.description" class="muted" style="margin: 0 0 10px">{{ card.description }}</p>
          <div class="interaction-fields">
            <div v-for="field in card.fields" :key="field.name" class="field">
              <label v-if="field.type === 'checkbox'" class="check-row">
                <input
                  type="checkbox"
                  :checked="Boolean(formDrafts[card.request_id]?.[field.name])"
                  @change="setFormValue(card.request_id, field.name, ($event.target as HTMLInputElement).checked)"
                />
                <span>{{ field.label }}<span v-if="field.required" style="color: var(--danger)"> *</span></span>
              </label>
              <template v-else>
                <span>{{ field.label }}<span v-if="field.required" style="color: var(--danger)"> *</span></span>
                <textarea
                  v-if="field.type === 'textarea'"
                  rows="3"
                  :placeholder="field.placeholder || ''"
                  :value="String(formDrafts[card.request_id]?.[field.name] ?? '')"
                  @input="setFormValue(card.request_id, field.name, ($event.target as HTMLTextAreaElement).value)"
                />
                <select
                  v-else-if="field.type === 'select'"
                  :value="String(formDrafts[card.request_id]?.[field.name] ?? '')"
                  @change="setFormValue(card.request_id, field.name, ($event.target as HTMLSelectElement).value)"
                >
                  <option v-for="opt in field.options || []" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
                </select>
                <input
                  v-else
                  :type="field.type === 'number' ? 'number' : field.type === 'date' ? 'date' : 'text'"
                  :placeholder="field.placeholder || ''"
                  :value="String(formDrafts[card.request_id]?.[field.name] ?? '')"
                  @input="setFormValue(card.request_id, field.name, ($event.target as HTMLInputElement).value)"
                />
              </template>
            </div>
          </div>
          <div class="composer-row wrap" style="margin-top: 10px">
            <button class="btn primary" type="button" @click="submitForm(card)">{{ card.confirm_label || t("chat.submit") }}</button>
            <button class="btn soft" type="button" @click="preferFreeText(card)">{{ t("chat.preferFreeTextBtn") }}</button>
            <button class="btn ghost" type="button" @click="decide(card.request_id, 'deny')">{{ card.cancel_label || t("chat.cancel") }}</button>
          </div>
        </template>
        <template v-else>
          <div class="permission-head">
            <strong>{{ t("chat.permissionTitle", { tool: toolTitle(card.tool) }) }}</strong>
          </div>
          <pre v-if="cardCommand(card)" class="permission-cmd">{{ cardCommand(card) }}</pre>
          <p v-if="cardReason(card)" class="muted">{{ cardReason(card) }}</p>
          <p v-if="card.explicit_confirm" class="muted" style="font-size: 11.5px; margin: 4px 0 8px">
            {{ t("chat.explicitConfirmScopeHint") }}
          </p>
          <div class="composer-row wrap">
            <button class="btn primary" type="button" :title="t('chat.allowOnceTitle')" @click="decide(card.request_id, 'allow')">{{ t("chat.allowOnce") }}</button>
            <button v-if="!card.explicit_confirm" class="btn" type="button" :title="t('chat.allowSessionTitle')" @click="decide(card.request_id, 'allow_session')">{{ t("chat.allowSession") }}</button>
            <button v-if="!card.explicit_confirm" class="btn" type="button" :title="t('chat.allowAlwaysTitle')" @click="decide(card.request_id, 'allow_always')">{{ t("chat.allowAlways") }}</button>
            <button class="btn ghost danger" type="button" @click="decide(card.request_id, 'deny')">{{ t("chat.deny") }}</button>
            <button v-if="text.trim()" class="btn" type="button" :disabled="supplementing || stopping"
              @click="send(card)">{{ t("chat.denyAndRedirect") }}</button>
          </div>
        </template>
      </div>
      <div v-if="!busy && (failed || (!status && interruptSummary))" class="turn-outcome" role="status">
        <div v-if="failed" class="failure-row" :class="{ neutral: ['confirmation_pending', 'stopped'].includes(failed.code || '') }">
          <div>
            <p>{{ failed.message }}</p>
            <details v-if="failed.detail" class="failure-detail">
              <summary>{{ t("chat.details") }}</summary>
              <pre>{{ failed.detail }}</pre>
            </details>
          </div>
          <div class="failure-actions">
            <button v-if="failed.code === 'context'" class="btn primary" type="button" :disabled="compacting" @click="compactNow">{{ compacting ? t("chat.compacting") : t("chat.compactContext") }}</button>
            <button v-else-if="failed.code === 'stream'" class="btn primary" type="button" @click="load">{{ t("chat.reconnect") }}</button>
            <button v-else-if="failed.code === 'confirmation_pending'" class="btn" @click="relayWork(t('chat.reconfirmPrompt'))">{{ t("chat.reconfirmBtn") }}</button>
            <button v-else-if="lastUserRelay || failed.code === 'stale_work'" class="btn" type="button" @click="load">{{ t("work.checkStatus") }}</button>
            <template v-else-if="failed.code === 'budget'">
              <button class="btn primary" type="button" @click="continueTurn">{{ t("chat.continueExec") }}</button>
            </template>
            <template v-else-if="canContinueFailed">
              <button class="btn primary" type="button" @click="continueTurn">{{ t("chat.continueExec") }}</button>
              <button class="btn ghost" type="button" @click="retry">{{ t("chat.retryFromScratch") }}</button>
            </template>
            <button v-else class="btn primary" type="button" @click="retry">{{ t("chat.retry") }}</button>
          </div>
        </div>
        <div v-if="interruptSummary" class="turn-progress-card interrupted">
          <div class="tp-row">
            <strong v-if="!failed" class="tp-action">
              {{ interruptSummary.status === "stopped" ? t("chat.progress.stoppedTitle") : t("chat.progress.interruptedTitle") }}
            </strong>
            <span v-if="interruptSummary.last_action" class="tp-sub">{{ t("chat.progress.lastAction", { action: interruptSummary.last_action }) }}</span>
            <button type="button" class="btn ghost icon-btn compact tp-toggle" :aria-label="t('chat.progress.dismiss')" @click="interruptSummary = null"><NavIcon name="close" :size="13" /></button>
          </div>
          <div v-if="interruptExternalBadge || interruptSummary.produced_files?.length" class="tp-meta">
            <span v-if="interruptExternalBadge" class="tp-pill" :class="'ext-' + interruptExternalBadge.cls">{{ interruptExternalBadge.text }}</span>
            <template v-if="interruptSummary.produced_files?.length">
              <span class="tp-files-label">{{ t("chat.progress.producedFiles") }}:</span>
              <span v-for="fn in interruptSummary.produced_files" :key="fn" class="tp-file-chip">{{ cleanDisplayPath(fn) }}</span>
            </template>
          </div>
        </div>
      </div>
    </div>
    <div
      v-if="sessionId && showFiles"
      class="pane-resizer"
      :title="t('chat.resizeFilesTitle')"
      @mousedown="startFilesResize"
      @dblclick="filesWidth = 400"
    />
    <FileManager v-if="sessionId && showFiles" ref="fileManager" :session-id="sessionId" compact
      :preview-path="previewPath" @previewed="previewPath = ''"
      :producing-files="busy ? (liveProgress?.produced_files || []) : []"
      :style="{ width: filesWidth + 'px', flexBasis: filesWidth + 'px', flexShrink: 0 }"
      @close="closeFiles" @changed="refreshFiles" @reference="path => mention(` @${JSON.stringify(path)} `)" />
    <button v-if="showJump" class="jump-bottom" type="button" @click="scrollToBottom">{{ t("chat.jumpToBottom") }}</button>
    </div>
    <div class="composer" :class="{ dragging }">
      <button v-if="pendingWorkStep && !workPanelOpen" class="btn soft" @click="emit('workbench')">{{ t("chat.pendingWorkConfirm", { label: pendingWorkStep.label }) }}</button>
      <button v-else-if="!workPanelOpen && !busy && !detail?.work?.goal_met && detail?.work?.external_unadopted_count" class="btn soft" @click="emit('workbench')">
        {{ t("chat.progress.extReceived", { count: detail.work.external_unadopted_count }) }}
      </button>
      <button v-else-if="!workPanelOpen && !busy && detail?.work?.result_conclusion" class="link-btn work-excerpt"
        @click="emit('workbench')">{{ detail.work.result_conclusion }}</button>
      <slot name="quick-prompts" :busy="busy" />
      <p v-if="error" class="error">{{ error }}</p>
      <p v-if="editingSeq != null" class="hint">{{ t("chat.editingNotice") }}<button class="link-btn" type="button" @click="cancelEdit">{{ t("chat.cancelEdit") }}</button></p>
      <ul v-if="pendingFiles.length || uploadedDraftPaths.length" class="pending-files">
        <li v-for="(path, index) in uploadedDraftPaths" :key="path">
          {{ path }}
          <button class="link-btn" type="button" :aria-label="t('chat.removeFileAria', { name: path })" :disabled="supplementing || (busy && !turnId)" @click="uploadedDraftPaths.splice(index, 1)">{{ t("chat.remove") }}</button>
        </li>
        <li v-for="(file, index) in pendingFiles" :key="index">
          {{ file.name }} <span class="muted">{{ formatSize(file.size) }}</span>
          <button class="link-btn" type="button" :aria-label="t('chat.removeFileAria', { name: file.name })" @click="removePending(index)">{{ t("chat.remove") }}</button>
        </li>
      </ul>
      <ul v-if="slashItems.length || mentionQuery !== null" class="composer-menu" role="listbox">
        <template v-if="slashItems.length">
          <li v-for="(item, index) in slashItems" :key="item.key" :class="{ active: index === menuIndex }" role="option" @mousedown.prevent="pickSlash(item)">
            <strong>{{ item.label }}</strong> <span class="muted">{{ item.hint }}</span>
          </li>
        </template>
        <template v-else>
          <li v-if="!mentionItems.length" class="muted" role="status">{{ mentionQuery ? t("chat.noMatchingFiles") : t("chat.noWorkspaceFiles") }}</li>
          <li v-for="(file, index) in mentionItems" :key="file.path" :class="{ active: index === menuIndex }" role="option" @mousedown.prevent="pickMention(file)">
            <strong>@{{ file.path }}</strong> <span class="muted">{{ file.kind === "dir" ? t("chat.folder") : formatSize(file.size) }}{{ (file as MentionCandidate).home ? " · " + t("files.shortcutHome") : "" }}</span>
          </li>
        </template>
      </ul>
      <div
        v-if="detail?.work && detail.work.visibility !== 'private'"
        class="archive-visibility-bar"
        role="note"
      >
        <span>{{ t("chat.archiveVisibilityBar") }}</span>
        <button type="button" class="link-btn" @click="router.push('/chat/new')">
          {{ t("chat.startPrivateNewChat") }}
        </button>
      </div>
      <div class="composer-box">
        <textarea
          ref="composerBox"
          :disabled="!composerKey || switchingWork"
          v-model="text"
          rows="2"
          :placeholder="dragging ? t('chat.dropPlaceholder') : activeInteractiveCard ? t('chat.composerPlaceholderInteractive') : t('chat.composerPlaceholder')"
          @keydown="onComposerKey"
          @paste="onPaste"
        />
        <div class="composer-row">
          <div class="composer-tools">
            <input ref="fileInput" type="file" multiple hidden @change="onFiles" />
            <button
              class="composer-tool-btn composer-attach-btn"
              type="button"
              :title="t('chat.attachFileTitle')"
              :aria-label="t('chat.attachFileTitle')"
              @click="fileInput?.click()"
            >
              <NavIcon name="paperclip" :size="14" />
              <span class="btn-label">{{ t("chat.filesBtn") }}</span>
            </button>
            <button v-if="sawBrowser && detail?.browser?.available" class="composer-tool-btn" type="button" @click="emit('browser')">{{ t("browser.eyebrow") }}</button>
            <span v-if="sessionId && detail && usage && usageKnown && usagePercent >= 70" class="context-trigger-wrap">
              <button
                type="button"
                class="meta-chip meta-chip-btn context-pill"
                :class="{ on: contextOpen }"
                :aria-expanded="contextOpen"
                :title="usageKnown ? t('chat.contextTitleKnown', { percent: usagePercent, tokens: usage.context_tokens ?? 0, limit: usage.context_limit || 200000 }) : t('chat.contextTitlePending')"
                @click="contextOpen = !contextOpen"
              >
                <span class="usage-dot" :class="{ warn: usagePercent >= 70, full: usagePercent >= 90 }"></span>
                <span class="meta-val">{{ usageKnown ? `${usagePercent}%` : t("chat.pendingMeasure") }}</span>
              </button>
              <div v-if="contextOpen" class="context-popover" role="region" :aria-label="t('chat.contextManageAria')">
                <div class="context-popover-head">
                  <strong>{{ t("chat.contextUsageHeading", { value: usageKnown ? `${usagePercent}%` : t("chat.pendingMeasure") }) }}</strong>
                  <span class="muted">{{ usageKnown ? usage.context_tokens : "—" }} / {{ usage.context_limit || 200000 }}</span>
                </div>
                <div class="usage-bar usage-bar-wide" :class="{ warn: usagePercent >= 70, full: usagePercent >= 90 }">
                  <i :style="{ width: `${Math.min(usagePercent, 100)}%` }"></i>
                </div>
                <p class="muted context-popover-meta">{{ t("chat.contextPopoverDesc") }}</p>
                <p class="muted context-popover-meta">{{ t("chat.cumulativeTokens", { input: (usage.input_tokens || 0) + (usage.turn_input_tokens || 0), output: (usage.output_tokens || 0) + (usage.turn_output_tokens || 0) }) }}</p>
                <div class="context-popover-actions">
                  <button
                    class="btn compact"
                    type="button"
                    :disabled="busy || compacting"
                    :title="t('chat.compactBtnTitle')"
                    @click="contextOpen = false; compactNow()"
                  >
                    {{ compacting ? t("chat.compactingShort") : t("chat.compactContext") }}
                  </button>
                  <button
                    class="btn ghost compact"
                    type="button"
                    :disabled="busy || clearing"
                    :title="t('chat.clearContextTitle')"
                    @click="contextOpen = false; clearContextNow()"
                  >
                    {{ clearing ? t("chat.clearingShort") : t("chat.clearContext") }}
                  </button>
                </div>
              </div>
            </span>
            <ExecutionModePicker :key="sessionId" :state="executionMode" :error="modeError" :saving="modeSaving"
              :save="changeMode" @refresh="refreshMode" />
            <ModelSwitcher
              v-if="!sessionId || detail"
              :session-id="sessionId"
              :pending-choice="pendingModel"
              @selected="pendingModel = $event"
              :detail="detail"
              :running="busy"
              @changed="(d) => { detail = d; emit('updated', d); }"
            />
          </div>
          <div class="composer-send">
            <button v-if="busy" class="btn compact composer-stop" type="button" :disabled="stopping" @click="stop">{{ stopping ? t("chat.stopping") : t("chat.stop") }}</button>
            <button
              v-if="busy && sessionId && text.trim()"
              class="btn soft compact"
              type="button"
              :disabled="stopping"
              :title="t('chat.stopAndRedirectTitle')"
              @click="stopAndRedirect"
            >
              {{ t("chat.stopAndRedirect") }}
            </button>
            <button
              class="btn primary composer-send-btn"
              type="button"
              :title="activeInteractiveCard ? t('chat.sendFreeTextReplyTitle') : busy ? t('chat.queueFollowUpTitle') : t('chat.send')"
              :disabled="!composerKey || switchingWork || modeSaving || (activeInteractiveCard ? (!sessionId || supplementing || (!text.trim() && !pendingFiles.length && !uploadedDraftPaths.length)) : (busy && (!sessionId || !turnId || stopping || supplementing || (!text.trim() && !pendingFiles.length && !uploadedDraftPaths.length))))"
              @click="send()"
            >
              {{ activeInteractiveCard ? t("chat.sendFreeTextReply") : busy ? t("chat.queueFollowUp") : t("chat.send") }}
            </button>
          </div>
        </div>
      </div>
      <div v-if="isLanding && (enterpriseTemplates.length || templateSearch)" class="landing-below">
        <div class="landing-section-head">
          <span class="landing-section-label">{{ t("chat.commonTemplates") }}</span>
          <div class="landing-section-right">
            <input
              v-if="templateTotal > 3 || templateSearch"
              v-model="templateSearch"
              class="landing-search-inline"
              type="search"
              :aria-label="t('chat.commonTemplates')"
              :placeholder="t('work.stage.searchTemplate')"
            />
            <RouterLink v-if="templateTotal > 3" to="/ledger?tab=templates" class="link-btn landing-all-link">
              {{ t("chat.viewAllTemplates", { count: templateTotal }) }}
            </RouterLink>
          </div>
        </div>
        <p v-if="!enterpriseTemplates.length && templateSearch" class="muted landing-empty-msg">{{ t("work.stage.noTemplate") }}</p>
        <div v-else class="landing-tpl-list">
          <button
            v-for="tpl in enterpriseTemplates.slice(0, 3)"
            :key="tpl.kind"
            class="landing-tpl-row"
            type="button"
            :title="tpl.trigger_hint || tpl.title"
            @click="emit('launchTemplate', tpl)"
          >
            <span class="landing-tpl-main">
              <strong class="landing-tpl-title">{{ tpl.title }}</strong>
              <span class="landing-tpl-meta">
                <span>{{ domainText(tpl.domain) }}</span>
                <template v-if="tpl.lamps?.length">
                  <span class="dot-sep">·</span>
                  <span>{{ tpl.lamps.length === 1 ? t("ledger.stepCountSingle") : t("ledger.stepCount", { count: tpl.lamps.length }) }}</span>
                </template>
              </span>
            </span>
            <NavIcon name="chevron-right" :size="14" class="landing-arrow" />
          </button>
        </div>
      </div>
    </div>
    <div
      v-if="confirmDeleteSession && sessionId && !studio"
      class="modal-mask"
      role="dialog"
      aria-modal="true"
      :aria-label="t('chat.confirmDeleteChatAria')"
      @click.self="confirmDeleteSession = false"
      @keydown.escape="confirmDeleteSession = false"
    >
      <div class="modal-panel" style="max-width: 420px">
        <header class="modal-head">
          <h3 class="modal-title">{{ t("chat.deleteChat") }}</h3>
          <button class="btn ghost icon-btn" type="button" :aria-label="t('chat.close')" @click="confirmDeleteSession = false"><NavIcon name="close" :size="15" /></button>
        </header>
        <div class="modal-body">
          <p style="margin: 0 0 14px; font-size: 13.5px; line-height: 1.55">
            {{ t("chat.deleteSessionConfirmMsg", { title: detail?.title || t("chat.thisSession") }) }}
          </p>
        </div>
        <footer class="modal-foot">
            <button type="button" class="btn ghost" @click="confirmDeleteSession = false">{{ t("chat.cancel") }}</button>
            <button type="button" class="btn danger" @click="removeSession">{{ t("chat.confirmDelete") }}</button>
        </footer>
      </div>
    </div>
    </template>
  </section>
</template>

<style scoped>
.work-excerpt { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; text-align: left; }
.execution-banner-text {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex: 1 1 auto;
}
.execution-banner-text > span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.turn-progress-card {
  margin: 12px 0 4px;
  padding: 10px 0 2px;
  border-top: 1px solid var(--line, #e6dfd3);
  background: transparent;
  font-size: 12.5px;
  color: var(--ink-soft, #3a352e);
}
.turn-outcome {
  margin: 10px 0;
  border: 1px solid #e4d4bd;
  border-radius: 8px;
  background: #fcf8f1;
  overflow-wrap: anywhere;
}
.turn-outcome:has(.failure-row:not(.neutral)) { border-color: #ebc5bf; background: #fff7f6; }
.failure-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; padding: 11px 14px; font-size: 13px; }
.failure-row > div:first-child { flex: 1 1 170px; min-width: 0; }
.failure-row p { margin: 0; }
.failure-row .failure-actions { margin-left: auto; max-width: 100%; }
.turn-progress-card.interrupted { border: 0; background: transparent; margin: 0; padding: 0 14px 10px; }
.failure-row + .interrupted { padding-top: 0; }
.tp-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.tp-spinner {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  border: 1.5px solid var(--line-strong, #d5cbb9);
  border-top-color: var(--brand, #8a4b12);
  flex-shrink: 0;
  animation: tp-spin 850ms linear infinite;
}
@keyframes tp-spin {
  to { transform: rotate(360deg); }
}
.tp-action {
  font-weight: 500;
  color: var(--ink, #1c1916);
}
.tp-sub {
  color: var(--muted, #645d53);
  font-size: 12px;
}
.tp-elapsed {
  font: 12px/1 ui-monospace, SFMono-Regular, Menlo, monospace;
  color: var(--muted-light, #857c70);
  font-variant-numeric: tabular-nums;
}
.tp-toggle {
  margin-left: auto;
  font-size: 12px;
}
.tp-meta {
  display: flex;
  align-items: center;
  gap: 6px 10px;
  flex-wrap: wrap;
  margin-top: 5px;
  padding-left: 20px;
  font-size: 12px;
  color: var(--muted, #645d53);
}
.tp-pill {
  display: inline-flex;
  align-items: center;
  font-size: 12px;
  font-weight: 500;
}
.tp-pill.retry {
  color: var(--brand, #8a4b12);
}
.tp-pill.ext-safe {
  color: var(--good, #21663d);
}
.tp-pill.ext-preview {
  color: var(--brand, #8a4b12);
}
.tp-pill.ext-pending {
  color: var(--pending, #275875);
}
.reply-files { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
.reply-file { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; min-width: 0; padding: 5px 10px; border: 1px solid var(--line); border-radius: 8px; }
.reply-file .link-btn { overflow-wrap: anywhere; white-space: normal; text-align: start; }
.reply-file small { color: var(--muted); font-size: 11px; }
.tp-files-label {
  color: var(--muted-light, #857c70);
}
.tp-file-chip {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11.5px;
  color: var(--ink-soft, #3a352e);
  background: var(--seal-soft, #ede7db);
  padding: 1px 6px;
  border-radius: 4px;
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tp-more {
  color: var(--muted-light, #857c70);
}
</style>

<style scoped>
.chat-pane {
  container-type: inline-size;
  container-name: chat-pane;
}
.header-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 10px;
  border-radius: 6px;
  font-size: 13px;
  white-space: nowrap;
  flex-shrink: 0;
}
.header-more-btn {
  width: 32px;
  height: 32px;
  padding: 0;
  border-radius: 6px;
  color: var(--muted);
}
.header-more-btn:hover {
  color: var(--ink);
}
.header-count {
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--seal-soft, #efeae0);
  color: var(--ink-soft, #3b3630);
  line-height: 1.2;
}
@container chat-pane (max-width: 560px) {
  .header-action-btn {
    padding: 0 8px;
    gap: 4px;
  }
  .header-action-btn .btn-label {
    display: none;
  }
}
.model-warn-bar {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 7px 20px;
  background: #fbf5ea;
  border-bottom: 1px solid #eadcc4;
  font-size: 12.5px;
  color: #7c4b14;
}
.model-warn-link {
  color: var(--brand, #8a4b12);
  font-weight: 500;
  text-decoration: none;
  white-space: nowrap;
}
.model-warn-link:hover {
  text-decoration: underline;
}
.composer-box {
  container-type: inline-size;
  container-name: composer;
}
@container composer (max-width: 520px) {
  .composer-attach-btn {
    width: 30px;
    padding: 0;
    justify-content: center;
  }
  .composer-attach-btn .btn-label {
    display: none;
  }
}
@container composer (max-width: 420px) {
  .composer-tools :deep(.meta-caret) {
    display: none;
  }
  .composer-tools :deep(.model-switcher) {
    max-width: 132px;
    flex-basis: 132px;
  }
}
.work-response { display:grid; gap:8px; margin:12px 0; background:var(--paper); border:1px solid var(--line);
  border-radius:12px; padding:16px; overflow-wrap:anywhere; font-size:14px; }
.work-response p { margin:0; }
.work-response button { justify-self:start; }
.landing-head-spacer {
  flex: 1 1 auto;
}
.chat-pane.is-landing > .chat-header {
  background: transparent;
  border-bottom-color: transparent;
}
.chat-pane.is-landing > .chat-body {
  flex: 0 0 auto;
  margin-top: auto;
  overflow: visible;
}
.chat-pane.is-landing > .chat-body > .scroll {
  overflow: visible;
  padding-top: 0;
  padding-bottom: 14px;
}
.chat-pane.is-landing .empty {
  padding: 0;
  text-align: left;
}
.chat-pane.is-landing > .composer {
  margin-bottom: auto;
  padding-top: 0;
  padding-bottom: 48px;
}
.landing-hero-head {
  display: flex;
  align-items: center;
  gap: 10px;
}
.landing-title {
  margin: 0;
  font-size: 21px;
  font-weight: 600;
  letter-spacing: -0.02em;
  line-height: 1.3;
  color: var(--ink);
  text-wrap: balance;
}
.landing-below {
  margin-top: 18px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.landing-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 24px;
}
.landing-section-right {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}
.missing-state {
  max-width: 480px;
  margin: auto;
  padding: 48px 32px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 10px;
}
.missing-state h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: var(--ink);
}
.missing-state p {
  margin: 0 0 6px;
  font-size: 13.5px;
}
.landing-search-inline {
  width: 256px;
  max-width: 100%;
  height: 26px;
  padding: 0 9px;
  font-size: 12px;
  border-radius: var(--r-sm, 6px);
}
.landing-section-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--muted-light, #857c70);
}
.landing-all-link {
  font-size: 12px;
  color: var(--muted, #645d53);
  text-decoration: none;
}
.landing-all-link:hover {
  color: var(--ink);
  text-decoration: none;
}
.landing-empty-msg {
  margin: 4px 0 0;
  font-size: 12.5px;
}
.landing-tpl-list {
  display: flex;
  flex-direction: column;
  border-top: 1px solid #ece6dc;
}
.landing-tpl-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  padding: 10px 6px;
  border: 0;
  border-bottom: 1px solid #ece6dc;
  border-radius: 0;
  background: transparent;
  text-align: left;
  color: var(--ink);
  cursor: pointer;
  transition: background-color 120ms ease;
}
.landing-tpl-row:hover {
  background: rgba(28, 25, 20, 0.03);
}
.landing-tpl-main {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px 12px;
  flex: 1 1 auto;
  min-width: 0;
}
.landing-tpl-title {
  font-size: 13.5px;
  font-weight: 500;
  color: var(--ink);
  line-height: 1.4;
}
.landing-tpl-meta {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted-light, #857c70);
  font-variant-numeric: tabular-nums;
}
.landing-arrow {
  flex-shrink: 0;
  color: var(--muted-light, #857c70);
  opacity: 0.6;
  transition: opacity 120ms ease, color 120ms ease;
}
.landing-tpl-row:hover .landing-arrow {
  color: var(--ink);
  opacity: 1;
}
@media (max-width: 640px) {
  .chat-pane.is-landing > .composer {
    padding-bottom: 20px;
  }
  .landing-title {
    font-size: 18px;
  }
}
.suggestion-buttons { display:flex; flex-wrap:wrap; gap:8px; }
.card-close-btn { margin-left: auto; padding: 2px 7px; font-size: 13px; line-height: 1.2; }
.tool-window-toggle { margin: 6px 0 4px; font-size: 12px; }
.skip-required-banner {
  margin: 6px 0 8px;
  padding: 6px 10px;
  border-radius: 6px;
  font-size: 12.5px;
  line-height: 1.45;
  color: #8c5319;
  background: rgba(182, 124, 52, 0.12);
}
.tp-producing-tag {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 600;
  color: #8c5319;
  background: rgba(182, 124, 52, 0.16);
}
.archive-visibility-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 10px;
  padding: 4px 10px;
  margin-bottom: 6px;
  border-radius: 7px;
  background: var(--surface-soft, #faf7f2);
  border: 1px solid var(--line);
  font-size: 11.5px;
  color: var(--muted);
}
.message.relay-event {
  align-self: stretch;
  max-width: 100%;
  background: transparent;
  border: 0;
  padding: 2px 0;
  margin: 4px 0;
  box-shadow: none;
  display: flex;
  justify-content: center;
}
.relay-event-bar {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  padding: 4px 12px;
  border-radius: 999px;
  background: var(--surface-soft, #f6f2ea);
  border: 1px solid var(--line, #e6dfd3);
  color: var(--muted, #645d53);
  font-size: 12px;
  line-height: 1.4;
}
.relay-event-check {
  color: var(--good, #256c42);
  font-weight: 700;
  flex-shrink: 0;
}
.tool-tech-bar {
  display: flex;
  justify-content: flex-end;
  margin: 4px 0 2px;
  font-size: 11.5px;
}
.tool-simple-list {
  margin: 4px 0 0;
}
.tool-raw-name {
  margin-left: 5px;
  font-size: 11px;
  color: var(--muted);
  background: rgba(120, 113, 108, 0.1);
  padding: 0 5px;
  border-radius: 4px;
}
</style>
