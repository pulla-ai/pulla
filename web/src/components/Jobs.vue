<script setup lang="ts">
import { computed, onMounted, ref, watch, onBeforeUnmount } from "vue";
import {
  api,
  formatSchedule,
  formatShortTime,
  formatTime,
  getTimezone,
  type ChatSessionSummary,
  type JobInfo,
  type JobRun,
} from "../api";
import ConfirmButton from "./ConfirmButton.vue";
import NavIcon from "./NavIcon.vue";
import { sessionBusiness, sessionLabel } from "../utils/sessionLabel";
import { t } from "../i18n";

const jobs = ref<JobInfo[]>([]);
const runs = ref<Record<string, JobRun[]>>({});
const openRuns = ref("");
const sessions = ref<ChatSessionSummary[]>([]);
const error = ref("");
const formError = ref("");
const scheduleError = ref("");
const sessionError = ref("");
const showForm = ref(false);
const editingId = ref("");
const filter = ref<"all" | "repeat" | "once">("all");
const timezone = getTimezone();
const previewAt = ref("");
const sessionQuery = ref("");
const showChoices = ref(false);

const tomorrow = (() => {
  const d = new Date();
  d.setDate(d.getDate() + 1);
  d.setHours(9, 0, 0, 0);
  return d;
})();

function pad(n: number) {
  return String(n).padStart(2, "0");
}

function ymd(d: Date) {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

const form = ref({
  title: "",
  prompt: "",
  mode: "repeat" as "repeat" | "once" | "advanced",
  freq: "daily" as "hourly" | "daily" | "weekly",
  date: ymd(tomorrow),
  time: "09:00",
  weekday: "1",
  advanced: "",
  session_mode: "new" as "new" | "continue",
  session_id: "",
  session_title: "",
});

const exampleAt = computed(() => `${ymd(tomorrow)} ${form.value.time || "09:00"}`);

const visibleJobs = computed(() => {
  if (filter.value === "all") return jobs.value;
  return jobs.value.filter((job) => {
    const kind = (job.schedule || "").trim().startsWith("at ") ? "once" : "repeat";
    return kind === filter.value;
  });
});

const sessionChoices = computed(() => {
  const needle = sessionQuery.value.trim().toLowerCase();
  return sessions.value
    .filter((item) => {
      if (!needle) return true;
      return [item.title, item.work_brief?.subject, item.work_brief?.intent, item.work_id, formatTime(item.updated_at)]
        .some(value => value?.toLowerCase().includes(needle));
    })
    .slice(0, 20);
});

function expression(): string {
  const f = form.value;
  if (f.mode === "advanced") return f.advanced.trim();
  if (f.mode === "once") return `at ${f.date} ${f.time}`;
  if (f.freq === "hourly") return "0 * * * *";
  const [h, m] = (f.time || "09:00").split(":");
  if (f.freq === "weekly") return `${Number(m) || 0} ${Number(h) || 9} * * ${f.weekday}`;
  return `${Number(m) || 0} ${Number(h) || 9} * * *`;
}

async function refreshPreview() {
  scheduleError.value = "";
  previewAt.value = "";
  const schedule = expression();
  if (!schedule) return;
  try {
    const result = await api.previewJob(schedule);
    previewAt.value = result.next_run_at || "";
  } catch (item) {
    scheduleError.value = item instanceof Error ? item.message : t("jobs.errPreview");
  }
}

watch(
  () => [form.value.mode, form.value.freq, form.value.date, form.value.time, form.value.weekday, form.value.advanced],
  () => {
    if (showForm.value) refreshPreview();
  },
);

function resetForm() {
  sessionQuery.value = "";
  showChoices.value = false;
  editingId.value = "";
  formError.value = "";
  scheduleError.value = "";
  sessionError.value = "";
  form.value = {
    title: "",
    prompt: "",
    mode: "repeat",
    freq: "daily",
    date: ymd(tomorrow),
    time: "09:00",
    weekday: "1",
    advanced: "",
    session_mode: "new",
    session_id: "",
    session_title: "",
  };
  previewAt.value = "";
}

function openCreate() {
  resetForm();
  showForm.value = true;
  refreshPreview();
}

function parseIntoForm(job: JobInfo) {
  const text = (job.schedule || "").trim();
  const next = {
    ...form.value,
    title: job.title,
    prompt: job.prompt,
    session_mode: (job.session_mode as "new" | "continue") || "new",
    session_id: job.session_id || "",
    session_title: "",
  };
  if (job.session_id) {
    const found = sessions.value.find((item) => item.id === job.session_id);
    next.session_title = found ? sessionLabel(found) : t("jobs.selectedSessionFallback");
    sessionQuery.value = found?.title || "";
  }
  const everyHour = /^every\s+1h$/i.test(text) || text === "0 * * * *";
  const daily = text.match(/^(\d+)\s+(\d+)\s+\*\s+\*\s+\*$/);
  const weekly = text.match(/^(\d+)\s+(\d+)\s+\*\s+\*\s+(\d+)$/);
  const at = text.match(/^at\s+(.+)$/i);
  if (everyHour) {
    next.mode = "repeat";
    next.freq = "hourly";
  } else if (daily) {
    next.mode = "repeat";
    next.freq = "daily";
    next.time = `${daily[2].padStart(2, "0")}:${daily[1].padStart(2, "0")}`;
  } else if (weekly) {
    next.mode = "repeat";
    next.freq = "weekly";
    next.time = `${weekly[2].padStart(2, "0")}:${weekly[1].padStart(2, "0")}`;
    next.weekday = weekly[3];
  } else if (at) {
    next.mode = "once";
    const raw = at[1].trim();
    const dt = new Date(raw.includes("T") ? raw : raw.replace(" ", "T"));
    if (!Number.isNaN(dt.getTime())) {
      next.date = ymd(dt);
      next.time = `${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
    }
  } else {
    next.mode = "advanced";
    next.advanced = text;
  }
  form.value = next;
}

function openEdit(job: JobInfo) {
  resetForm();
  showForm.value = true;
  editingId.value = job.id;
  parseIntoForm(job);
  refreshPreview();
}

function pickSession(item: ChatSessionSummary) {
  form.value.session_id = item.id;
  form.value.session_title = sessionLabel(item);
  sessionQuery.value = item.title;
  showChoices.value = false;
  sessionError.value = "";
}

async function load() {
  error.value = "";
  try {
    jobs.value = (await api.listJobs()).jobs;
    sessions.value = (await api.listSessions()).sessions;
  } catch (item) {
    error.value = item instanceof Error ? item.message : t("jobs.errLoad");
  }
}

function onJobsWindowKeydown(event: KeyboardEvent) {
  if (event.key === "Escape" && showForm.value) {
    showForm.value = false;
    resetForm();
  }
}
if (typeof window !== "undefined") window.addEventListener("keydown", onJobsWindowKeydown);
onBeforeUnmount(() => {
  if (typeof window !== "undefined") window.removeEventListener("keydown", onJobsWindowKeydown);
});

async function save() {
  formError.value = "";
  scheduleError.value = "";
  sessionError.value = "";
  if (!form.value.prompt.trim()) {
    formError.value = t("jobs.errPromptRequired");
    return;
  }
  if (form.value.session_mode === "continue") {
    if (!form.value.session_id) {
      sessionError.value = t("jobs.errSelectSession");
      return;
    }
    if (!sessions.value.some((item) => item.id === form.value.session_id)) {
      sessionError.value = t("jobs.errSessionNotFound");
      return;
    }
  }
  const schedule = expression();
  try {
    await api.previewJob(schedule);
  } catch (item) {
    scheduleError.value =
      item instanceof Error
        ? item.message.replace(/at 20\d{2}-\d{2}-\d{2} \d{2}:\d{2}/, `at ${exampleAt.value}`)
        : t("jobs.errInvalidSchedule");
    return;
  }
  const payload = {
    title: form.value.title.trim() || t("jobs.defaultTitle"),
    prompt: form.value.prompt.trim(),
    schedule,
    session_mode: form.value.session_mode,
    session_id: form.value.session_mode === "continue" ? form.value.session_id : "",
  };
  try {
    if (editingId.value) await api.updateJob(editingId.value, payload);
    else await api.createJob(payload);
    showForm.value = false;
    resetForm();
    await load();
  } catch (item) {
    formError.value = item instanceof Error ? item.message : t("jobs.errSave");
  }
}

async function toggle(job: JobInfo) {
  await api.setJobEnabled(job.id, !job.enabled);
  await load();
}

async function remove(job: JobInfo) {
  await api.deleteJob(job.id);
  await load();
}

const runningJob = ref("");
const runNotice = ref("");

async function runNow(job: JobInfo) {
  if (runningJob.value) return;
  runningJob.value = job.id;
  runNotice.value = "";
  try {
    const run = await api.runJob(job.id);
    runNotice.value =
      run.status !== "ok"
        ? t("jobs.runFailed", { title: job.title, error: run.error || t("jobs.unknownReason") })
        : t("jobs.runSucceeded", { title: job.title });
    openRuns.value = job.id;
    runs.value[job.id] = (await api.jobRuns(job.id)).runs;
    await load();
  } catch (item) {
    runNotice.value = item instanceof Error ? item.message : t("jobs.errRun");
  } finally {
    runningJob.value = "";
  }
}

async function toggleRuns(job: JobInfo) {
  if (openRuns.value === job.id) {
    openRuns.value = "";
    return;
  }
  openRuns.value = job.id;
  runs.value[job.id] = (await api.jobRuns(job.id)).runs;
}

function isOnce(job: JobInfo) {
  return (job.schedule || "").trim().startsWith("at ");
}

function isJobRunning(job: JobInfo) {
  return runningJob.value === job.id || Boolean(job.running);
}

function jobStatusLabel(job: JobInfo) {
  if (isJobRunning(job)) return t("jobs.statusRunning");
  if (!job.enabled && isOnce(job) && job.last_run_at) return t("jobs.statusCompletedOnce");
  if (job.enabled && isOnce(job) && !job.next_run_at) return t("jobs.statusRunning");
  return job.enabled ? t("jobs.statusEnabled") : t("jobs.statusDisabled");
}

function jobStatusClass(job: JobInfo) {
  if (isJobRunning(job) || (job.enabled && isOnce(job) && !job.next_run_at)) return "st-warn";
  if (!job.enabled && isOnce(job) && job.last_run_at) return "st-done";
  return job.enabled ? "st-done" : "st-disabled";
}

function showNextRun(job: JobInfo): boolean {
  if (!job.enabled && isOnce(job) && job.last_run_at) return false;
  return true;
}

function showLastRun(job: JobInfo): boolean {
  return Boolean(job.last_run_at);
}

function nextRunText(job: JobInfo) {
  if (isJobRunning(job) || (job.enabled && isOnce(job) && !job.next_run_at)) {
    return t("jobs.nextRunRunning");
  }
  if (job.enabled && job.next_run_at) return formatShortTime(job.next_run_at);
  if (isOnce(job)) return t("jobs.nextRunNoMore");
  return job.enabled ? t("jobs.nextRunNone") : t("jobs.statusDisabled");
}

function runStatusLabel(run: JobRun) {
  if (run.status === "ok") return t("jobs.runOk");
  if (run.status === "running") return t("jobs.runRunning");
  return t("jobs.runFail");
}

function runStatusClass(run: JobRun) {
  if (run.status === "ok") return "draft";
  if (run.status === "running") return "draft";
  return "disabled";
}

function kindLabel(job: JobInfo) {
  return isOnce(job) ? t("jobs.kindOnce") : t("jobs.kindRepeat");
}

onMounted(load);
</script>

<template>
  <section class="page">
    <div class="page-head">
      <div class="page-head-title-row">
        <h1 class="title">{{ t("jobs.title") }}</h1>
        <span class="page-head-meta">{{ timezone }}</span>
      </div>
      <button class="btn primary" type="button" @click="openCreate()">{{ t("jobs.createBtn") }}</button>
    </div>
    <p v-if="error" class="error">{{ error }}</p>

    <div
      v-if="showForm"
      class="modal-mask"
      role="dialog"
      aria-modal="true"
      :aria-label="editingId ? t('jobs.modalEditTitle') : t('jobs.modalCreateTitle')"
      @click.self="
        showForm = false;
        resetForm();
      "
      @keydown.escape="
        showForm = false;
        resetForm();
      "
    >
      <div class="modal-panel">
        <header class="modal-head">
          <h3 class="modal-title">{{ editingId ? t("jobs.modalEditTitle") : t("jobs.modalCreateTitle") }}</h3>
          <button
            class="btn ghost icon-btn"
            type="button"
            :aria-label="t('jobs.close')"
            @click="
              showForm = false;
              resetForm();
            "
          >
            <NavIcon name="close" :size="15" />
          </button>
        </header>
        <div class="modal-body">
          <p v-if="formError" class="error">{{ formError }}</p>
          <label class="field">{{ t("jobs.fieldTitle") }} <input v-model="form.title" :placeholder="t('jobs.fieldTitlePlaceholder')" /></label>
          <label class="field">
            {{ t("jobs.fieldPrompt") }}
            <textarea v-model="form.prompt" :placeholder="t('jobs.fieldPromptPlaceholder')" rows="3" />
          </label>
          <div class="form-grid-2">
            <label class="field">
              {{ t("jobs.fieldType") }}
              <select v-model="form.mode">
                <option value="repeat">{{ t("jobs.modeRepeat") }}</option>
                <option value="once">{{ t("jobs.modeOnce") }}</option>
                <option value="advanced">{{ t("jobs.modeAdvanced") }}</option>
              </select>
            </label>
            <label v-if="form.mode === 'repeat'" class="field">
              {{ t("jobs.fieldFreq") }}
              <select v-model="form.freq">
                <option value="hourly">{{ t("jobs.freqHourly") }}</option>
                <option value="daily">{{ t("jobs.freqDaily") }}</option>
                <option value="weekly">{{ t("jobs.freqWeekly") }}</option>
              </select>
            </label>
            <label v-if="form.mode === 'once'" class="field">
              {{ t("jobs.fieldDate") }}
              <input v-model="form.date" type="date" :min="ymd(new Date())" />
            </label>
            <label v-if="form.mode !== 'advanced' && form.freq !== 'hourly'" class="field">
              {{ t("jobs.fieldTime") }}
              <input v-model="form.time" type="time" />
            </label>
            <label v-if="form.mode === 'repeat' && form.freq === 'weekly'" class="field">
              {{ t("jobs.fieldWeekday") }}
              <select v-model="form.weekday">
                <option value="1">{{ t("jobs.weekdayMon") }}</option>
                <option value="2">{{ t("jobs.weekdayTue") }}</option>
                <option value="3">{{ t("jobs.weekdayWed") }}</option>
                <option value="4">{{ t("jobs.weekdayThu") }}</option>
                <option value="5">{{ t("jobs.weekdayFri") }}</option>
                <option value="6">{{ t("jobs.weekdaySat") }}</option>
                <option value="0">{{ t("jobs.weekdaySun") }}</option>
              </select>
            </label>
          </div>
          <label v-if="form.mode === 'advanced'" class="field" :class="{ invalid: scheduleError }">
            {{ t("jobs.fieldExpr") }}
            <input v-model="form.advanced" :placeholder="t('jobs.exprPlaceholder', { example: exampleAt })" />
            <span v-if="scheduleError" class="field-error">{{ scheduleError }}</span>
            <span v-else class="muted">{{ t("jobs.exprHint", { example: exampleAt }) }}</span>
          </label>
          <p v-if="scheduleError && form.mode !== 'advanced'" class="field-error">{{ scheduleError }}</p>
          <p v-if="previewAt" class="preview-line">{{ t("jobs.nextRunPreview", { time: formatTime(previewAt), timezone }) }}</p>
          <p v-else-if="form.mode === 'once'" class="preview-line muted">{{ t("jobs.previewHintOnce") }}</p>

          <label class="field">
            {{ t("jobs.fieldSessionMode") }}
            <select v-model="form.session_mode">
              <option value="new">{{ t("jobs.sessionNew") }}</option>
              <option value="continue">{{ t("jobs.sessionContinue") }}</option>
            </select>
          </label>
          <div v-if="form.session_mode === 'continue'" class="field session-picker" :class="{ invalid: sessionError }">
            {{ t("jobs.pickSessionLabel") }}
            <input
              v-model="sessionQuery"
              type="search"
              :aria-label="t('jobs.pickSessionLabel')"
              :placeholder="t('jobs.pickSessionPlaceholder')"
              @focus="showChoices = true; ($event.target as HTMLInputElement).select()"
              @keydown.esc.stop.prevent="showChoices = false"
              @input="showChoices = true; form.session_id = ''; form.session_title = ''"
            />
            <p v-if="form.session_title" class="muted">{{ t("jobs.selectedSession", { title: form.session_title }) }}</p>
            <p v-if="sessionError" class="field-error">{{ sessionError }}</p>
            <ul v-if="showChoices" class="choices">
              <li v-if="!sessionChoices.length" class="muted" style="padding: 8px 12px">{{ t("jobs.noMatchingSessions") }}</li>
              <li v-for="item in sessionChoices" :key="item.id">
                <button type="button" @click="pickSession(item)">
                  <strong>{{ item.title }}</strong>
                  <div v-if="item.work_brief">{{ sessionBusiness(item) }}</div>
                  <div class="muted">{{ formatTime(item.updated_at) }}</div>
                </button>
              </li>
            </ul>
          </div>
        </div>
        <footer class="modal-foot">
            <button
              class="btn ghost"
              type="button"
              @click="
                showForm = false;
                resetForm();
              "
            >
              {{ t("jobs.cancel") }}
            </button>
            <button class="btn primary" type="button" @click="save">{{ t("jobs.saveBtn") }}</button>
        </footer>
      </div>
    </div>

    <div v-if="jobs.length || runNotice" class="section-head">
      <div v-if="jobs.length" class="segmented" style="max-width: 260px">
        <button class="seg-btn" :class="{ active: filter === 'all' }" type="button" @click="filter = 'all'">{{ t("jobs.filterAll") }}</button>
        <button class="seg-btn" :class="{ active: filter === 'repeat' }" type="button" @click="filter = 'repeat'">{{ t("jobs.filterRepeat") }}</button>
        <button class="seg-btn" :class="{ active: filter === 'once' }" type="button" @click="filter = 'once'">{{ t("jobs.filterOnce") }}</button>
      </div>
      <span v-if="runNotice" class="notice-bar">{{ runNotice }}</span>
    </div>

    <div v-if="!visibleJobs.length" class="card-block empty-card">
      <strong>{{ t("jobs.emptyTitle") }}</strong>
      <p class="hint">{{ t("jobs.emptyHint") }}</p>
    </div>

    <div v-else class="list-surface jobs-list">
      <article
        v-for="job in visibleJobs"
        :key="job.id"
        class="list-surface-row job-row"
        :class="{ 'is-disabled': !job.enabled }"
      >
        <header class="job-row-head">
          <div class="job-row-ident">
            <h2 class="job-row-title">{{ job.title }}</h2>
            <div class="job-row-meta">
              <span class="tag">{{ kindLabel(job) }}</span>
              <span class="job-schedule">{{ formatSchedule(job.schedule) }}</span>
            </div>
          </div>
          <span class="status-chip" :class="jobStatusClass(job)">
            <i class="status-dot" />{{ jobStatusLabel(job) }}
          </span>
        </header>

        <p class="card-desc">{{ job.prompt }}</p>

        <div class="job-row-foot">
          <div v-if="showNextRun(job) || showLastRun(job)" class="job-times">
            <span v-if="showNextRun(job)" :title="job.next_run_at ? formatTime(job.next_run_at) : undefined">{{ t("jobs.nextRun", { time: nextRunText(job) }) }}</span>
            <span v-if="showNextRun(job) && showLastRun(job)" class="dot-sep">·</span>
            <span v-if="showLastRun(job)" :title="job.last_run_at ? formatTime(job.last_run_at) : undefined">{{ t("jobs.lastRun", { time: formatShortTime(job.last_run_at) }) }}</span>
          </div>
          <div class="job-row-actions">
            <ConfirmButton
              :label="runningJob === job.id ? t('jobs.running') : t('jobs.runNow')"
              btn-class="btn soft compact"
              :confirm-text="t('jobs.runNow')"
              :cancel-text="t('jobs.cancel')"
              :danger="false"
              :disabled="!!runningJob"
              :message="t('jobs.runNowConfirmMsg', { title: job.title })"
              @confirm="runNow(job)"
            />
            <button class="btn ghost compact" type="button" @click="toggleRuns(job)">
              {{ openRuns === job.id ? t("jobs.hideRuns") : t("jobs.showRuns") }}
            </button>
            <div class="job-secondary-inline">
              <button class="btn ghost compact" type="button" @click="openEdit(job)">{{ t("jobs.edit") }}</button>
              <button class="btn ghost compact" type="button" @click="toggle(job)">
                {{ job.enabled ? t("jobs.disable") : t("jobs.enable") }}
              </button>
              <ConfirmButton
                :label="t('jobs.delete')"
                :confirm-text="t('jobs.deleteConfirmBtn')"
                :cancel-text="t('jobs.cancel')"
                :message="t('jobs.deleteConfirmMsg', { title: job.title })"
                @confirm="remove(job)"
              />
            </div>
            <details class="job-secondary-more">
              <summary class="btn ghost icon-btn compact" :title="t('chat.more')" :aria-label="t('chat.more')">
                <NavIcon name="more" :size="15" />
              </summary>
              <div class="job-more-menu">
                <button class="btn ghost compact" type="button" @click="openEdit(job)">{{ t("jobs.edit") }}</button>
                <button class="btn ghost compact" type="button" @click="toggle(job)">
                  {{ job.enabled ? t("jobs.disable") : t("jobs.enable") }}
                </button>
                <ConfirmButton
                  btn-class="btn ghost danger compact"
                  :label="t('jobs.delete')"
                  :confirm-text="t('jobs.deleteConfirmBtn')"
                  :cancel-text="t('jobs.cancel')"
                  :message="t('jobs.deleteConfirmMsg', { title: job.title })"
                  @confirm="remove(job)"
                />
              </div>
            </details>
          </div>
        </div>

        <div v-if="openRuns === job.id" class="job-runs-card">
          <p v-if="!(runs[job.id] || []).length" class="muted" style="margin: 0; font-size: 12.5px">
            {{ isJobRunning(job) ? t("jobs.runningNow") : t("jobs.noRuns") }}
          </p>
          <ul v-else class="job-runs-list">
            <li v-for="run in runs[job.id]" :key="run.id || run.started_at">
              <span class="job-run-time">{{ formatTime(run.started_at) }}</span>
              <span class="pill" :class="runStatusClass(run)">
                {{ runStatusLabel(run) }}
              </span>
              <span v-if="run.text" class="run-excerpt">{{ run.text }}</span>
              <span v-if="run.error" class="muted">{{ run.error }}</span>
              <RouterLink v-if="run.session_id" class="link-btn" :to="`/chat/${run.session_id}`">{{ t("jobs.openChat") }}</RouterLink>
            </li>
          </ul>
        </div>
      </article>
    </div>
  </section>
</template>

<style scoped>
.run-excerpt { min-width: 0; flex: 1; overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
.jobs-list {
  overflow: visible;
}
.job-row {
  display: grid;
  gap: 8px;
  container-type: inline-size;
  container-name: job-row;
}
.job-row.is-disabled {
  opacity: 0.72;
}
.job-row-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px 12px;
}
.job-row-ident {
  display: flex;
  align-items: center;
  gap: 6px 8px;
  flex-wrap: wrap;
  min-width: 0;
  flex: 1 1 auto;
}
.job-row-meta {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.job-row-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--ink);
  line-height: 1.35;
}
.job-schedule {
  font-size: 12.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.card-desc {
  margin: 0;
  max-width: 72ch;
  font-size: 13px;
  line-height: 1.55;
  color: var(--muted);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.job-row-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px 16px;
  flex-wrap: wrap;
  padding-top: 4px;
}
.job-times {
  font-size: 12px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.job-row-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: nowrap;
}
.job-secondary-inline {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.job-secondary-more {
  display: none;
  position: relative;
}
.job-secondary-more summary {
  list-style: none;
  width: 28px;
  height: 28px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}
.job-secondary-more summary::-webkit-details-marker {
  display: none;
}
.job-more-menu {
  position: absolute;
  right: 0;
  top: calc(100% + 4px);
  z-index: 15;
  min-width: 120px;
  padding: 5px;
  border-radius: 10px;
  background: var(--card, #fff);
  border: 1px solid var(--line);
  box-shadow: var(--shadow-md);
  display: grid;
  gap: 2px;
}
.job-more-menu :deep(.btn) {
  width: 100%;
  justify-content: flex-start;
}
@container job-row (max-width: 640px) {
  .job-secondary-inline {
    display: none;
  }
  .job-secondary-more {
    display: inline-block;
  }
}
.job-runs-card {
  margin-top: 4px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--surface-soft, #faf7f2);
  border: 1px solid var(--line);
}
.job-runs-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 6px;
  font-size: 12px;
}
.job-runs-list li {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.job-run-time {
  font-variant-numeric: tabular-nums;
}
</style>
