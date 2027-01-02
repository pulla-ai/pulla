const tokenKey = "pulla.token";
const actorKey = "pulla.actor";

type ApiLocale = "zh" | "en";
let localeReader: (() => ApiLocale) | null = null;

/** Register a reactive locale getter (wired by main.ts) without importing i18n directly. */
export function registerLocaleReader(reader: () => ApiLocale) {
  localeReader = reader;
}

function currentLocale(): ApiLocale {
  if (localeReader) return localeReader();
  try {
    if (typeof localStorage !== "undefined") {
      const saved = localStorage.getItem("pulla_locale");
      if (saved === "en" || saved === "zh") return saved;
    }
  } catch {
    // ignore storage access errors
  }
  try {
    if (typeof document !== "undefined" && typeof navigator !== "undefined" && navigator.language) {
      return navigator.language.toLowerCase().startsWith("zh") ? "zh" : "en";
    }
  } catch {
    // ignore navigator access errors
  }
  return "zh";
}

function isEnLocale(): boolean {
  return currentLocale() === "en";
}

function msg(zh: string, en: string): string {
  return isEnLocale() ? en : zh;
}

export function getToken(): string {
  return localStorage.getItem(tokenKey) || "";
}

export function setSession(token: string, actor: string) {
  localStorage.setItem(actorKey, actor);
  localStorage.setItem(tokenKey, token);
  if (typeof window !== "undefined") window.dispatchEvent(new Event("pulla:session"));
}

export function clearSession() {
  localStorage.removeItem(actorKey);
  localStorage.removeItem(tokenKey);
  if (typeof window !== "undefined") window.dispatchEvent(new Event("pulla:session"));
}

/** The signed-in name, for display only. Identity comes from the token. */
export function getActor(): string {
  return localStorage.getItem(actorKey) || "";
}

/** Notify the app after the complete identity is stored, including switches in another tab. */
export function observeSession(changed: (actor: string, previous: string, external: boolean) => void) {
  let previous = getToken() ? getActor() : "";
  function inspect(event: Event) {
    const external = event.type === "storage";
    const key = (event as StorageEvent).key;
    if (external && key !== tokenKey && key !== null) return;
    const actor = getToken() ? getActor() : "";
    if (previous === actor) return;
    const last = previous;
    previous = actor;
    for (let i = sessionStorage.length - 1; i >= 0; i--) {
      const key = sessionStorage.key(i)!;
      if (key === "pulla.searchHit" || /^pulla\.(handoff|open_template|ephemeral_open)\./.test(key)) sessionStorage.removeItem(key);
    }
    changed(actor, last, external);
  }
  window.addEventListener("storage", inspect);
  window.addEventListener("pulla:session", inspect);
  return () => {
    window.removeEventListener("storage", inspect);
    window.removeEventListener("pulla:session", inspect);
  };
}

/** Called when the server says the login is missing or expired. */
let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(handler: () => void) {
  onUnauthorized = handler;
}

function authHeaders(init?: HeadersInit): Headers {
  const headers = new Headers(init);
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (!headers.has("Accept-Language")) {
    headers.set("Accept-Language", isEnLocale() ? "en" : "zh-CN");
  }
  return headers;
}

export async function downloadFile(path: string, filename: string) {
  const identity = getToken();
  const response = await fetch(path, { headers: authHeaders(), credentials: "same-origin" });
  if (!response.ok) {
    throw new Error((await response.json().catch(() => ({}))).error || msg("导出成果失败", "Failed to export artifact"));
  }
  const blob = await response.blob();
  if (identity !== getToken()) {
    throw new Error(msg("账号已切换，请重新打开当前页面", "Account changed; please reopen this page"));
  }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function request<T>(path: string, init: RequestInit = {}, attempt = 0, identity = getToken()): Promise<T> {
  const checkIdentity = () => {
    if (identity !== getToken()) {
      throw new Error(msg("账号已切换，请重新打开当前页面", "Account changed; please reopen this page"));
    }
  };
  checkIdentity();
  const headers = authHeaders(init.headers);
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  try {
    const response = await fetch(path, { ...init, headers, credentials: "same-origin" });
    checkIdentity();
    const method = (init.method || "GET").toUpperCase();
    if ([502, 503, 504].includes(response.status) && method === "GET" && attempt < 2) {
      await new Promise((resolve) => setTimeout(resolve, 400 * (attempt + 1)));
      return request<T>(path, init, attempt + 1, identity);
    }
    const data = await response.json().catch(() => ({}));
    checkIdentity();
    if (!response.ok) {
      if (response.status === 401 && !path.startsWith("/api/auth/login") && !path.startsWith("/api/auth/setup")) {
        clearSession();
        onUnauthorized?.();
      }
      const fallback = [502, 503, 504].includes(response.status)
        ? msg("服务正在启动或重连中，请稍候片刻再试", "Service is starting or reconnecting; please try again shortly")
        : msg(`请求失败（${response.status}）`, `Request failed (${response.status})`);
      const error = new Error((data as { error?: string }).error || fallback);
      Object.assign(error, { status: response.status, code: data.code ?? data.detail?.code, request_id: data.request_id,
        expected_schema_keys: data.expected_schema_keys, actual_sent_keys: data.actual_sent_keys,
        request_preview: data.request_preview, debug_logs: data.debug_logs, traceback: data.traceback });
      if (response.status >= 500) {
        const reqId = response.headers.get("X-Request-ID") || msg("未知", "unknown");
        error.message += msg(`（请求编号：${reqId}）`, ` (Request ID: ${reqId})`);
      }
      throw error;
    }
    return data as T;
  } catch (err) {
    if ((err as { status?: number })?.status === 401) throw err;
    checkIdentity();
    const method = (init.method || "GET").toUpperCase();
    const message = err instanceof Error ? err.message : String(err);
    const transient = /failed to fetch|networkerror|load failed/i.test(message);
    if (transient && method === "GET" && attempt < 2) {
      await new Promise((resolve) => setTimeout(resolve, 400 * (attempt + 1)));
      return request<T>(path, init, attempt + 1, identity);
    }
    if (transient) {
      throw new Error(
        msg("服务正在启动或网络暂时不可用，请稍后再试", "Service is starting or network is temporarily unavailable; please try again later"),
      );
    }
    throw err;
  }
}

/** Durable SSE cursor. Transport reconnect never resends a user message or a tool. */
export async function* streamTurn(sessionId: string, turnId: string, signal: AbortSignal): AsyncGenerator<TurnEventPage> {
  let cursor = 0;
  let retries = 0;
  const identity = getToken();
  while (!signal.aborted) {
    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
    const connection = new AbortController();
    const cancel = () => connection.abort();
    signal.addEventListener("abort", cancel, { once: true });
    // The server sends a heartbeat every ten seconds, including during tool calls.
    let heartbeat = setTimeout(cancel, 30000);
    try {
      if (identity !== getToken()) throw new Error(msg("账号已切换", "Account changed"));
      const response = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}/events?stream=1&after=${cursor}`, {
        headers: authHeaders({ Accept: "text/event-stream" }), credentials: "same-origin", signal: connection.signal,
      });
      if (!response.ok || !response.body) {
        const error = new Error(msg(`连接回复失败（${response.status}）`, `Failed to connect to response stream (${response.status})`));
        Object.assign(error, { status: response.status });
        throw error;
      }
      reader = response.body.getReader();
      const decoder = new TextDecoder();
      let pending = "";
      while (!signal.aborted) {
        const { value, done } = await reader.read();
        if (done) break;
        clearTimeout(heartbeat);
        heartbeat = setTimeout(cancel, 30000);
        if (identity !== getToken()) return;
        pending += decoder.decode(value, { stream: true });
        let boundary: number;
        while ((boundary = pending.indexOf("\n\n")) >= 0) {
          if (signal.aborted || identity !== getToken()) return;
          const block = pending.slice(0, boundary); pending = pending.slice(boundary + 2);
          const lines = block.split("\n");
          const raw = lines.filter(l => l.startsWith("data:")).map(l => l.slice(5).trimStart()).join("\n");
          if (!raw) continue;
          const data = JSON.parse(raw);
          retries = 0;
          if (lines.includes("event: done")) {
            yield { turn: data, events: [] }; return;
          }
          if (data.seq > cursor) {
            cursor = data.seq;
            yield { turn: { id: turnId, status: "running" }, events: [data] };
          }
        }
      }
      if (!signal.aborted) throw new Error(msg("连接中断", "Connection interrupted"));
    } catch (error) {
      if (signal.aborted || identity !== getToken()) return;
      const status = (error as { status?: number }).status;
      if ((status && status < 500) || ++retries > 8) throw error;
      await new Promise(resolve => setTimeout(resolve, Math.min(3000, retries * 400)));
    } finally {
      clearTimeout(heartbeat);
      signal.removeEventListener("abort", cancel);
      connection.abort();
      await reader?.cancel().catch(() => {});
    }
  }
}

export const api = {
  authSetupStatus: () =>
    request<{ initialized: boolean; needs_setup: boolean; default_admin: string }>(
      "/api/auth/setup",
    ),
  authSetup: (name: string, password: string) =>
    request<{ token: string; actor: string; is_admin: boolean }>("/api/auth/setup", {
      method: "POST",
      body: JSON.stringify({ name, password }),
    }),
  login: (name: string, password: string) =>
    request<{ token: string; actor: string; is_admin: boolean }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ name, password }),
    }),
  logout: () => request<{ ok: boolean }>("/api/auth/logout", { method: "POST" }),
  changePassword: (current: string, password: string) =>
    request<{ ok: boolean; token: string }>("/api/auth/password", {
      method: "POST",
      body: JSON.stringify({ current, password }),
    }),
  listAccounts: () => request<{ accounts: { name: string; is_admin: boolean; can_design_templates: boolean }[] }>("/api/auth/accounts"),
  createAccount: (name: string, password: string) =>
    request<{ name: string }>("/api/auth/accounts", { method: "POST", body: JSON.stringify({ name, password }) }),
  me: () => request<{ actor: string; roles: string[]; can_manage_connectors: boolean; can_manage_skills: boolean; can_manage_mcp: boolean; is_admin: boolean; can_design_templates: boolean; model_configured: boolean; model?: ModelSettings }>("/api/me"),
  listTemplates: () => request<{ templates: TemplateSummary[] }>("/api/templates"),
  deleteTemplate: (id: string) =>
    request<{ ok: boolean; id: string; mode?: "deleted" | "archived"; order_count?: number }>(`/api/templates/${id}`, {
      method: "DELETE",
    }),
  disableTemplate: (id: string) =>
    request<TemplateSummary>(`/api/templates/${id}/disable`, { method: "POST", body: "{}" }),
  enableTemplate: (id: string) =>
    request<TemplateSummary>(`/api/templates/${id}/enable`, { method: "POST", body: "{}" }),
  createTemplate: (title = "") =>
    request<TemplateDetail>("/api/templates", { method: "POST", body: JSON.stringify({ title }) }),
  getTemplate: (id: string) => request<TemplateDetail>(`/api/templates/${id}`),
  saveDraft: (id: string, draft: TemplateDraft, draft_no?: number) =>
    request<TemplateDetail>(`/api/templates/${id}/draft`, {
      method: "PUT",
      body: JSON.stringify({ draft, draft_no }),
    }),
  uploadMaterial: async (id: string, file: File) => {
    const body = new FormData();
    body.append("file", file);
    return request<MaterialInfo>(`/api/templates/${id}/materials`, { method: "POST", body });
  },
  sendMessage: (id: string, text: string) =>
    request<MessageResult>(`/api/templates/${id}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  publish: (id: string) =>
    request<{ ref: string; version: number }>(`/api/templates/${id}/publish`, {
      method: "POST",
      body: JSON.stringify({ confirmed: true }),
    }),
  beginRevision: (id: string) =>
    request<TemplateDetail>(`/api/templates/${id}/revisions`, { method: "POST", body: JSON.stringify({}) }),
  duplicateTemplate: (id: string) =>
    request<TemplateDetail>(`/api/templates/${id}/duplicate`, { method: "POST", body: JSON.stringify({}) }),
  exportTemplate: (id: string) => request<Record<string, unknown>>(`/api/templates/${id}/export`),
  importTemplatePack: (declaration: string, format: "json" | "yaml") =>
    request<TemplateDetail>("/api/templates/import-pack", {
      method: "POST",
      body: JSON.stringify({ declaration, format }),
    }),
  versions: (id: string) => request<{ versions: VersionInfo[] }>(`/api/templates/${id}/versions`),
  handlers: () => request<{ handlers: HandlerInfo[] }>("/api/handlers"),

  listSessions: (q = "", source = "") => {
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (source) params.set("source", source);
    const suffix = params.toString() ? `?${params}` : "";
    return request<{ sessions: ChatSessionSummary[] }>(`/api/sessions${suffix}`);
  },
  setSessionFlags: (id: string, flags: { pinned?: boolean; builder_sandbox?: boolean }) =>
    request<ChatSessionDetail>(`/api/sessions/${id}`, { method: "PATCH", body: JSON.stringify(flags) }),
  rewindSession: (id: string, seq: number) =>
    request<ChatSessionDetail>(`/api/sessions/${id}/rewind`, { method: "POST", body: JSON.stringify({ seq }) }),
  createSession: (title = "", workOpening = false, opening?: import("./workApi").OpeningInput) =>
    request<ChatSessionDetail>("/api/sessions", { method: "POST", body: JSON.stringify({ title, work_opening: workOpening, ...(opening && { intended_template_kind: opening.kind, intent: opening.intent, scope: opening.scope, continues: opening.continues, continues_kind: opening.continues_kind, allow_new_from_active: opening.allow_new_from_active }) }) }),
  getSession: (id: string, signal?: AbortSignal, limit = 48) =>
    request<ChatSessionDetail>(`/api/sessions/${id}${limit ? `?message_limit=${limit}` : ''}`, { signal }),
  olderMessages: (id: string, before: number) =>
    request<{messages: ChatTurn[]; has_older_messages: boolean}>(`/api/sessions/${id}/messages?before=${before}&limit=48`),
  renameSession: (id: string, title: string) =>
    request<ChatSessionDetail>(`/api/sessions/${id}`, { method: "PATCH", body: JSON.stringify({ title }) }),
  deleteSession: (id: string, ifEmpty = false) => request<{ ok: boolean; id: string }>(`/api/sessions/${id}${ifEmpty ? "?if_empty=1" : ""}`, { method: "DELETE" }),
  continueWork: (id: string, order: import("./workApi").Order, step: string, text: string) => {
    const request_id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, "0")).join("");
    const continue_work = { kind: order.kind, order_id: order.order_id, revision: order.revision, step, request_id };
    return request<{ turn_id: string; status: string }>(`/api/sessions/${id}/messages?ack=1`,
      { method: "POST", body: JSON.stringify({ text, continue_work }) });
  },
  startRelay: (id: string, relay_id: string, retry_turn_id?: string | null, manual_retry = false) =>
    request<{ turn_id: string; status: string }>(`/api/sessions/${id}/messages?ack=1`,
      { method: "POST", body: JSON.stringify({ relay_id, retry_turn_id, manual_retry }) }),
  sendChat: (id: string, text: string, asyncMode = false) =>
    request<ChatMessageResult & { turn_id?: string; status?: string; session_id?: string }>(
      `/api/sessions/${id}/messages${asyncMode ? "?ack=1" : ""}`,
      { method: "POST", body: JSON.stringify({ text, async: asyncMode }) },
    ),
  startSession: (text: string, asyncMode = true) =>
    request<ChatMessageResult & { turn_id?: string; status?: string; session_id?: string; session?: ChatSessionDetail }>(
      "/api/sessions/start",
      { method: "POST", body: JSON.stringify({ text, async: asyncMode }) },
    ),
  turnEvents: (sessionId: string, turnId: string, after = 0) =>
    request<TurnEventPage>(`/api/sessions/${sessionId}/turns/${turnId}/events?after=${after}`),
  stopTurn: (sessionId: string, turnId: string, signal?: AbortSignal) =>
    request<{ ok: boolean; running?: boolean }>(`/api/sessions/${sessionId}/turns/${turnId}/stop`, { method: "POST", signal }),
  cancelSupplement: (sid: string, turn: string, input: string) =>
    request(`/api/sessions/${sid}/turns/${turn}/supplement/${input}`, { method: "DELETE" }),
  supplementTurn: (sessionId: string, turnId: string, text: string) =>
    request<{ ok: boolean; input_id: string; state: string; session?: ChatSessionDetail }>(
      `/api/sessions/${sessionId}/turns/${turnId}/supplement`,
      { method: "POST", body: JSON.stringify({ text }) },
    ),
  stopTask: (sessionId: string, taskId: string) =>
    request<{ ok: boolean; task_id: string }>(`/api/sessions/${sessionId}/tasks/${taskId}/stop`, { method: "POST" }),
  resolvePermission: (
    sessionId: string,
    requestId: string,
    decision: "allow" | "allow_session" | "allow_always" | "deny",
    answers?: Record<string, unknown>,
    opts?: { free_text?: string; reason?: string },
  ) =>
    request<{ ok: boolean; message?: ChatTurn }>(`/api/sessions/${sessionId}/permissions`, {
      method: "POST",
      body: JSON.stringify({
        request_id: requestId,
        decision,
        ...(answers ? { answers } : {}),
        ...(opts?.free_text !== undefined ? { free_text: opts.free_text } : {}),
        ...(opts?.reason !== undefined ? { reason: opts.reason } : {}),
      }),
    }),
  bindWork: (sessionId: string, kind: string, orderId: string) =>
    request<ChatSessionDetail>(`/api/sessions/${sessionId}/work`, {
      method: "POST",
      body: JSON.stringify({ kind, order_id: orderId }),
    }),
  unbindWork: (sessionId: string) =>
    request<ChatSessionDetail>(`/api/sessions/${sessionId}/work`, { method: "DELETE" }),
  listWorks: () => request<{ works: WorkSummary[] }>("/api/works"),
  getWork: (kind: string, orderId: string) => request<WorkSummary>(`/api/works/${kind}/${orderId}`),
  runtimeStatus: () => request<RuntimeStatus>("/api/runtime"),
  compactSession: (id: string, note = "") =>
    request<{ ok: boolean; path: string; session: ChatSessionDetail }>(`/api/sessions/${id}/compact`, {
      method: "POST",
      body: JSON.stringify({ note }),
    }),
  clearContext: (id: string) =>
    request<{ ok: boolean; session: ChatSessionDetail }>(`/api/sessions/${id}/clear-context`, {
      method: "POST",
      body: JSON.stringify({}),
    }),
  listFolders: () => request<{ folders: SessionFolder[] }>("/api/session-folders"),
  createFolder: (name: string) =>
    request<SessionFolder>("/api/session-folders", { method: "POST", body: JSON.stringify({ name }) }),
  renameFolder: (id: string, name: string) =>
    request<SessionFolder>(`/api/session-folders/${id}`, { method: "PATCH", body: JSON.stringify({ name }) }),
  deleteFolder: (id: string) => request<{ ok: boolean }>(`/api/session-folders/${id}`, { method: "DELETE" }),
  classifySession: (id: string, payload: { folder_id?: string | null; tags?: string[] }) =>
    request<ChatSessionDetail>(`/api/sessions/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  setWorkspace: (id: string, path: string) =>
    request<ChatSessionDetail>(`/api/sessions/${id}/workspace`, { method: "POST", body: JSON.stringify({ path }) }),
  listFiles: (id: string, subdir = "") =>
    request<{ files: WorkspaceFile[] }>(`/api/sessions/${id}/files${subdir ? `?subdir=${encodeURIComponent(subdir)}` : ""}`),
  readFile: (id: string, path: string) =>
    request<WorkspaceFileContent>(`/api/sessions/${id}/files/${path.split('/').map(encodeURIComponent).join('/')}`),
  deleteFile: (id: string, path: string) =>
    request<{ ok: boolean; path: string; kind?: string }>(`/api/sessions/${id}/files/${path.split('/').map(encodeURIComponent).join('/')}`, { method: "DELETE" }),
  uploadFile: async (id: string, file: File, path?: string) => {
    const body = new FormData();
    body.append("file", file);
    if (path) body.append("path", path);
    return request<WorkspaceFile & { path: string }>(`/api/sessions/${id}/files`, { method: "POST", body });
  },
  downloadFile: async (id: string, path: string, filename?: string) => {
    const headers = authHeaders();
    const response = await fetch(`/api/sessions/${id}/files/${path.split('/').map(encodeURIComponent).join('/')}?download=1`, { headers });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error((data as { error?: string }).error || msg(`下载失败（${response.status}）`, `Download failed (${response.status})`));
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename || path.split("/").pop() || "download";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  },

  mySkills: () => request<{ skills: AccountSkill[] }>("/api/skills?summary=1"),
  createSkill: (payload: { name: string; body: string; title?: string; description?: string }) =>
    request<AccountSkill>("/api/skills", { method: "POST", body: JSON.stringify(payload) }),
  updateSkill: (name: string, payload: { body: string; title?: string; description?: string }) =>
    request<AccountSkill>(`/api/skills/${name}`, { method: "PUT", body: JSON.stringify(payload) }),
  installSkill: (name: string, payload: { follow?: boolean; version?: number } = {}) =>
    request<AccountSkill>(`/api/skills/${name}/install`, { method: "POST", body: JSON.stringify(payload) }),
  enableSkill: (name: string) => request<AccountSkill>(`/api/skills/${name}/enable`, { method: "POST", body: "{}" }),
  disableSkill: (name: string) => request<AccountSkill>(`/api/skills/${name}/disable`, { method: "POST", body: "{}" }),
  uninstallSkill: (name: string) => request<{ ok: boolean }>(`/api/skills/${name}`, { method: "DELETE" }),
  catalogSkills: () => request<{ skills: EnterpriseSkill[] }>("/api/catalog/skills"),
  enterpriseSkills: () => request<{ skills: EnterpriseSkill[] }>("/api/enterprise/skills"),
  publishSkill: (payload: { name: string; body: string; title?: string; description?: string; mandatory?: boolean }) =>
    request<EnterpriseSkill>("/api/enterprise/skills", { method: "POST", body: JSON.stringify(payload) }),
  setEnterpriseSkill: (name: string, enabled: boolean) =>
    request<EnterpriseSkill>(`/api/enterprise/skills/${name}/${enabled ? "enable" : "disable"}`, { method: "POST", body: "{}" }),
  setEnterpriseSkillMandatory: (name: string, mandatory: boolean) =>
    request<EnterpriseSkill>(`/api/enterprise/skills/${name}/mandatory`, { method: "POST", body: JSON.stringify({ mandatory }) }),
  getEnterpriseSkill: (name: string) => request<EnterpriseSkill & { body?: string; versions?: { version: number }[] }>(`/api/enterprise/skills/${name}`),

  myMcp: () => request<{ subscriptions: McpSubscription[] }>("/api/mcp"),
  catalogMcp: () => request<{ services: McpServiceInfo[] }>("/api/catalog/mcp"),
  subscribeMcp: (payload: { service: string; tools?: string[]; credentials?: Record<string, string> }) =>
    request<McpSubscription>("/api/mcp/subscriptions", { method: "POST", body: JSON.stringify(payload) }),
  updateMcp: (name: string, payload: Record<string, unknown>) =>
    request<McpSubscription>(`/api/mcp/subscriptions/${name}`, { method: "PATCH", body: JSON.stringify(payload) }),
  unsubscribeMcp: (name: string) => request<{ ok: boolean }>(`/api/mcp/subscriptions/${name}`, { method: "DELETE" }),
  enterpriseMcp: () => request<{ services: McpServiceInfo[] }>("/api/enterprise/mcp"),
  registerMcp: (payload: Record<string, unknown>) =>
    request<McpServiceInfo>("/api/enterprise/mcp", { method: "POST", body: JSON.stringify(payload) }),
  setEnterpriseMcp: (name: string, enabled: boolean) =>
    request<McpServiceInfo>(`/api/enterprise/mcp/${name}/${enabled ? "enable" : "disable"}`, { method: "POST", body: "{}" }),
  discoverMcp: (payload: Record<string, unknown>) =>
    request<McpDiscovery>("/api/enterprise/mcp/discover", { method: "POST", body: JSON.stringify(payload) }),
  checkMcp: (name: string, payload: { sync?: boolean } = {}) =>
    request<McpCheck>(`/api/enterprise/mcp/${encodeURIComponent(name)}/check`, { method: "POST", body: JSON.stringify(payload) }),
  setMcpTools: (name: string, tools: McpTool[]) =>
    request<McpServiceInfo>(`/api/enterprise/mcp/${encodeURIComponent(name)}/tools`, { method: "POST", body: JSON.stringify({ tools }) }),

  listJobs: () => request<{ jobs: JobInfo[] }>("/api/jobs"),
  createJob: (payload: Record<string, unknown>) =>
    request<JobInfo>("/api/jobs", { method: "POST", body: JSON.stringify(payload) }),
  getJob: (id: string) => request<JobInfo>(`/api/jobs/${id}`),
  updateJob: (id: string, payload: Record<string, unknown>) =>
    request<JobInfo>(`/api/jobs/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  setJobEnabled: (id: string, enabled: boolean) =>
    request<JobInfo>(`/api/jobs/${id}/${enabled ? "enable" : "disable"}`, { method: "POST", body: "{}" }),
  deleteJob: (id: string) => request<{ ok: boolean; id: string }>(`/api/jobs/${id}`, { method: "DELETE" }),
  jobRuns: (id: string) => request<{ runs: JobRun[] }>(`/api/jobs/${id}/runs`),
  runJob: (id: string) => request<JobRun>(`/api/jobs/${id}/run`, { method: "POST", body: "{}" }),
  tickJobs: (now?: string) =>
    request<{ runs: JobRun[] }>("/api/jobs/tick", { method: "POST", body: JSON.stringify(now ? { now } : {}) }),
  previewJob: (schedule: string) =>
    request<{ kind: string; expression: string; next_run_at: string | null }>("/api/jobs/preview", {
      method: "POST",
      body: JSON.stringify({ schedule }),
    }),

  getCommandAllows: () => request<{ allows: CommandAllow[] }>("/api/settings/command-allows"),
  deleteCommandAllow: (id: string) =>
    request<{ allows: CommandAllow[] }>(`/api/settings/command-allows/${encodeURIComponent(id)}`, { method: "DELETE" }),
  getTools: () => request<{ tools: BuiltInTool[] }>("/api/settings/tools"),
  saveTools: (policies: Record<string, string>) =>
    request<{ tools: BuiltInTool[] }>("/api/settings/tools", { method: "PUT", body: JSON.stringify({ policies }) }),
  notifications: () => request<{ items: NotificationItem[]; unread: number }>("/api/notifications"),
  dismissNotifications: (ids: string[]) => request<{ items: NotificationItem[]; unread: number }>("/api/notifications/dismiss", { method: "POST", body: JSON.stringify({ ids }) }),
  readNotifications: (ids?: string[]) =>
    request<{ items: NotificationItem[]; unread: number }>("/api/notifications/read", {
      method: "POST",
      body: JSON.stringify(ids ? { ids } : {}),
    }),
  getModel: () => request<ModelSettings>("/api/settings/model"),
  saveModel: (payload: { api_key?: string; model?: string; base_url?: string }) =>
    request<ModelSettings>("/api/settings/model", { method: "PUT", body: JSON.stringify(payload) }),
  browserStatus: () => request<BrowserStatus>("/api/browser/status"),
  browserPreview: (start = false, tab = "", size?: { width: number; height: number }, after?: string, signal?: AbortSignal) => {
    const query = new URLSearchParams({ start: start ? "1" : "0" });
    if (tab) query.set("tab", tab);
    if (size) {
      query.set("width", String(size.width));
      query.set("height", String(size.height));
    }
    if (after) query.set("after", after);
    return request<BrowserFrame>("/api/browser/preview?" + query, { signal });
  },
  browserViewTicket: (start = false) =>
    request<{ ticket: string }>("/api/browser/view-ticket", {
      method: "POST",
      body: JSON.stringify({ start }),
    }),
  browserVncUrl: (ticket: string) => {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${window.location.host}/api/browser/vnc?ticket=${encodeURIComponent(ticket)}`;
  },
  browserTakeover: () => request<BrowserStatus>("/api/browser/takeover", { method: "POST" }),
  browserRelease: () => request<BrowserStatus>("/api/browser/release", { method: "POST" }),
  browserInput: (input: BrowserInput) =>
    request<{ ok: boolean; url?: string; tab?: string }>("/api/browser/input", { method: "POST", body: JSON.stringify(input) }),
};

export const DEFAULT_TIMEZONE = "Asia/Shanghai";
const timezoneKey = "pulla.timezone";

export const TIMEZONES = [
  { value: "Asia/Shanghai", label: "上海（Asia/Shanghai）", labelEn: "Shanghai (Asia/Shanghai)" },
  { value: "Asia/Hong_Kong", label: "香港（Asia/Hong_Kong）", labelEn: "Hong Kong (Asia/Hong_Kong)" },
  { value: "UTC", label: "UTC", labelEn: "UTC" },
] as const;

export function getTimezones(): { value: string; label: string }[] {
  const en = isEnLocale();
  return TIMEZONES.map((z) => ({ value: z.value, label: en ? z.labelEn : z.label }));
}

export function getTimezone(): string {
  return localStorage.getItem(timezoneKey) || DEFAULT_TIMEZONE;
}

export function setTimezone(zone: string) {
  const value = zone.trim() || DEFAULT_TIMEZONE;
  localStorage.setItem(timezoneKey, value);
}

function formatDateTimeParts(
  date: Date,
  timeZone: string,
  withSeconds: boolean,
): { date: string; time: string; zoneName: string } {
  const tz = timeZone || DEFAULT_TIMEZONE;
  const build = (zone: string) => {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: zone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: withSeconds ? "2-digit" : undefined,
      timeZoneName: "shortOffset",
      hour12: false,
    }).formatToParts(date);
    const get = (type: string) => parts.find((p) => p.type === type)?.value || "";
    const rawHour = get("hour");
    const hour = rawHour === "24" ? "00" : rawHour;
    const d = `${get("year")}-${get("month")}-${get("day")}`;
    const t = withSeconds ? `${hour}:${get("minute")}:${get("second")}` : `${hour}:${get("minute")}`;
    const zoneName = get("timeZoneName") || zone;
    return { date: d, time: t, zoneName };
  };
  try {
    return build(tz);
  } catch {
    return build(DEFAULT_TIMEZONE);
  }
}

export function formatTime(iso?: string | null, timeZone = getTimezone(), withSeconds = false): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const { date: d, time: t } = formatDateTimeParts(date, timeZone, withSeconds);
  return `${d} ${t}`;
}

export function formatTimeWithZone(iso?: string | null, timeZone = getTimezone(), withSeconds = true): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const tz = timeZone || DEFAULT_TIMEZONE;
  const { date: d, time: t, zoneName } = formatDateTimeParts(date, tz, withSeconds);
  return `${d} ${t} (${zoneName} · ${tz})`;
}

export function formatShortTime(iso?: string | null, timeZone = getTimezone()): string {
  return formatTime(iso, timeZone, false);
}

export type TemplateLampPreview = {
  id: string;
  label: string;
  kind: "delivery" | "capture" | "action" | string;
  confirm?: boolean;
  optional?: boolean;
  stoppable?: boolean;
};

export type TemplateSummary = {
  connector_unverified?: boolean;
  tags?: string[]; access_mode?: string;
  id: string;
  kind: string;
  title: string;
  status: string;
  current_version: number | null;
  ref: string;
  domain?: string;
  route_count?: number;
  order_count?: number;
  archived_count?: number;
  active_count?: number;
  lamps?: TemplateLampPreview[];
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
};

export type TemplateDraft = {
  kind?: string;
  title?: string;
  goals?: Record<string, string>;
  route_labels?: Record<string, string>;
  slots?: SlotDraft[];
  routes?: RouteDraft[];
  select?: unknown[];
  sources?: Record<string, unknown>;
};

export type SlotDraft = {
  id: string;
  label: string;
  description: string;
  kind: "delivery" | "capture" | "action" | string;
  handler?: string;
  tool?: string;
};

export type RouteDraft = {
  id: string;
  label: string;
  steps: string[];
  confirm?: string[];
  available_when?: Record<string, unknown>;
};

export type TemplateDetail = TemplateSummary & {
  draft: { draft_no: number; editor?: string; created_at: string; created_by: string; body: TemplateDraft };
  issues: { code: string; message: string }[];
  ready: boolean;
  focus: string;
  conversation_id?: string;
  turns?: { seq: number; role: string; body: { text?: string }; created_at: string }[];
  materials?: MaterialInfo[];
  versions?: VersionInfo[];
};

export type MaterialInfo = {
  sha256: string;
  filename: string;
  media_type: string;
  size: number;
  excerpt?: string;
};

export type VersionInfo = {
  kind: string;
  version: number;
  ref: string;
  published_at: string;
  published_by: string;
  is_current?: boolean;
  order_count: number;
};

export type HandlerInfo = { name: string; kind: string; description: string };

export type MessageResult = {
  text: string;
  tool_trace: { name: string; ok: boolean; error?: string }[];
  model_configured: boolean;
  model?: ModelSettings;
  draft: TemplateDetail["draft"];
  issues: TemplateDetail["issues"];
  ready: boolean;
  focus: string;
  turns: TemplateDetail["turns"];
};

export type ChatSessionSummary = {
  relay_pending?: boolean;
  work_brief?: { id: string; subject: string; intent: string; status: string };
  id: string;
  kind: string;
  title: string;
  preview: string;
  created_at: string;
  updated_at: string;
  work_id?: string | null;
  work_kind?: string | null;
  connector_id?: string | null;
  pinned?: boolean;
  match?: string;
  source?: string;
  title_locked?: boolean;
  folder_id?: string | null;
  tags?: string[];
  usage?: SessionUsage | null;
  model_preset?: string | null;
};

export type ToolStep = {
  name: string;
  arguments?: Record<string, unknown>;
  ok?: boolean;
  error?: string | null;
  output?: string;
  duration_ms?: number | null;
  running?: boolean;
};

export type WorkLinkItem = {
  earlier?: boolean;
  kind: string;
  order_id: string;
  title?: string;
  subject?: string;
  status?: string;
  revision?: number;
  step?: string;
  waiting_confirm?: boolean;
  next?: string;
  url: string;
};

export type ChatTurn = {
  seq: number;
  role: string;
  body: { turn_id?: string; text?: string; tool_trace?: ToolStep[]; error_code?: string; status?: string; work_links?: WorkLinkItem[]; work_relay_id?: string; source?: string };
  created_at: string;
};

export type WorkspaceFile = { path: string; name?: string; kind?: string; size?: number; modified?: number; shared?: boolean };

export type WorkspaceFileContent = WorkspaceFile & { text?: string; binary?: boolean };

export type SkillOrigin = {
  name: string;
  title?: string;
  description?: string;
  source?: string;
  override?: string;
  version?: number | null;
  follow_latest?: boolean;
};

export type WorkSummary = {
  result_conclusion?: string;
  external_write_count?: number;
  external_adopted_count?: number;
  external_error_count?: number;
  external_attempt_count?: number;
  external_receipt_count?: number;
  external_unadopted_count?: number;
  visibility?: string;
  last_external_write?: string;
  last_external_write_at?: string;
  external_attempted?: boolean;
  goal_met?: boolean;
  id?: string;
  order_id?: string;
  kind: string;
  title?: string;
  intent?: string;
  subject?: string;
  status?: string;
  revision?: number;
  next?: string;
  error?: string;
  steps?: { id: string; label: string; state: string; kind?: string; waiting_confirm?: boolean; missing?: string; description?: string }[];
  frozen?: { message?: string };
};

export type PersonalExecutionMode = "strict" | "default" | "permissive";
export type ExecutionMode = PersonalExecutionMode | "full_auto";
export type ExecutionPreferences = { default_permission_level: PersonalExecutionMode; allow_full_auto: boolean; policy_revision: number };
export type SessionPermission = ExecutionPreferences & {
  permission_level: ExecutionMode | "";
  effective_permission_level: ExecutionMode;
  full_auto_accepted_at: string;
};
export type FullAutoConsent = { terms_accepted: true; confirm_steps: number; ack_phrase?: string; policy_revision?: number };

export const executionApi = {
  defaultMode: (mode: PersonalExecutionMode) => request<ExecutionPreferences>("/api/settings/execution", { method: "PUT", body: JSON.stringify({ permission_level: mode }) }),
  validate: (consent: FullAutoConsent) => request<ExecutionPreferences>("/api/settings/execution/consent", { method: "POST", body: JSON.stringify({full_auto_consent: consent}) }),
  preferences: () => request<ExecutionPreferences>("/api/settings/execution"),
  session: (id: string) => request<SessionPermission>(`/api/sessions/${id}/permission`),
  change: (id: string, mode: ExecutionMode | "", makeDefault: boolean, consent?: FullAutoConsent) =>
    request<SessionPermission>(`/api/sessions/${id}/permission`, { method: "PATCH",
      body: JSON.stringify({ permission_level: mode, make_default: makeDefault, full_auto_consent: consent }) }),
  enterprise: (enabled: boolean) => request<{ allow_full_auto: boolean }>("/api/settings/enterprise/execution", {
    method: "PUT", body: JSON.stringify({ allow_full_auto: enabled }),
  }),
};

export type PendingExternalState = {
  state: "preview_not_sent" | "sent_pending_reconcile";
  step: string;
  step_label: string;
  request_id?: string;
};

export type TurnProgress = {
  action: string;
  retry_reason?: string | null;
  retry_count?: number;
  started_at?: string;
  produced_files: string[];
  pending_external?: PendingExternalState | null;
};

export type TurnInterruptSummary = {
  test_write_count?: number;
  turn_test_attempts?: number;
  test_unconfirmed?: number;
  status: string;
  last_action?: string;
  started_at?: string;
  ended_at?: string;
  produced_files: string[];
  pending_external?: PendingExternalState | null;
  external_state: "none" | "preview_not_sent" | "sent_pending_reconcile";
};

export type ChatSessionDetail = ChatSessionSummary & Partial<SessionPermission> & {
  messages: ChatTurn[];
  has_older_messages?: boolean;
  files: WorkspaceFile[];
  skills: SkillOrigin[];
  model_configured: boolean;
  model?: ModelSettings;
  browser: BrowserStatus;
  work?: WorkSummary | null;
  builder_id?: string;
  builder_sandbox?: boolean;
  intended_template_kind?: string;
  work_card?: import("./workApi").WorkCard;
  work_queue?: {
    id: string;
    kind: string;
    title: string;
    intent: string;
    order_id?: string;
    ready?: boolean;
    stage?: "incomplete" | "queued" | "needs_delivery" | "waiting_confirm" | "frozen" | "done" | "in_progress" | "unknown";
  }[];
  work_suggestion?: {
    id: string; action: "finish" | "handoff"; order_id: string; subject: string; label?: string;
    recipient?: string; reason?: string; removed?: string[]; result?: "dismissed" | "sent" | "finished" | "stale" | "unavailable"; revision: number; current_revision?: number;
  };
  work_relay?: {relay_id: string; revision: number; instruction: string; status: string; turn_id?: string | null};
  browser_used?: number | boolean;
  runtime?: string;
  sdk_available?: boolean;
  active_turn_id?: string | null;
  pending_permissions?: PendingPermission[];
  turn_progress?: TurnProgress | null;
  last_interrupt_summary?: TurnInterruptSummary | null;
  workspace?: string;
};

export type AskQuestionOption = { label: string; description?: string };
export type AskQuestion = {
  question: string;
  header?: string;
  multiSelect?: boolean;
  options: AskQuestionOption[];
};

export type InteractionFieldOption = { label: string; value: string };
export type InteractionField = {
  name: string;
  label: string;
  type: "text" | "textarea" | "number" | "date" | "select" | "checkbox";
  required?: boolean;
  placeholder?: string;
  default?: string | number | boolean;
  options?: InteractionFieldOption[];
};

export type PendingPermission = {
  kind?: "permission" | "question" | "form";
  request_id: string;
  tool: string;
  questions?: AskQuestion[];
  title?: string;
  description?: string;
  fields?: InteractionField[];
  confirm_label?: string;
  cancel_label?: string;
  arguments?: Record<string, unknown>;
  reason?: string;
  created_at?: string;
  expires_at?: string;
  session_id?: string;
};

export type TurnEventPage = {
  turn: { id: string; status: string; result?: Record<string, unknown> };
  events: { seq: number; type: string; data: Record<string, unknown>; created_at?: string }[];
};

export type RuntimeStatus = {
  sdk_available: boolean;
  model_configured: boolean;
  model?: ModelSettings;
  runtime: string;
};

export type ChatMessageResult = {
  text: string;
  tool_trace: { name: string; ok: boolean; error?: string }[];
  model_configured: boolean;
  model?: ModelSettings;
  freeze: { tools: { name: string }[]; degraded: { service: string; reason: string }[] };
  session: ChatSessionDetail;
};

export type AccountSkill = {
  completed_orders?: number;
  name: string;
  title: string;
  description: string;
  source: string;
  follow_latest: boolean;
  pin_version: number | null;
  version?: number | null;
  enabled: boolean;
  mandatory?: boolean;
  body?: string;
  forked_from?: string | null;
  usage_count?: number;
  last_used_at?: string | null;
};

export type EnterpriseSkill = {
  completed_orders?: number;
  name: string;
  title: string;
  description: string;
  status: string;
  mandatory?: boolean;
  current_version: number | null;
  updated_at?: string;
  body?: string;
  version?: number;
  usage_count?: number;
  unique_actors?: number;
  last_used_at?: string | null;
};

export type McpServiceInfo = {
  name: string;
  title: string;
  description: string;
  transport: string;
  config: Record<string, unknown>;
  auth_schema: { key: string; label: string }[];
  tools: McpTool[];
  status: string;
  health?: McpHealth;
};

export type McpTool = {
  seal_for_work?: boolean;
  name: string;
  description?: string;
  title?: string;
  input_schema?: Record<string, unknown>;
  readonly?: boolean;
  readonly_source?: "annotation" | "admin" | "default";
  destructive?: boolean;
  annotations?: Record<string, unknown>;
};

export type McpHealth = {
  status: "ok" | "degraded" | "down" | "unknown";
  error: string;
  checked_at: string | null;
  last_ok_at: string | null;
  tool_count: number;
  elapsed_ms?: number;
  source: string | null;
};

export type McpDiscovery = {
  ok: boolean;
  status: string;
  error: string;
  elapsed_ms: number;
  tool_count: number;
  tools: McpTool[];
};

export type McpCheck = {
  ok: boolean;
  status: string;
  error: string;
  elapsed_ms: number;
  health: McpHealth;
  added: string[];
  missing: string[];
  service: McpServiceInfo;
};

export type McpSubscription = {
  service: string;
  tools: string[] | null;
  enabled: boolean;
  credential_keys: string[];
  has_credentials: boolean;
  catalog: McpServiceInfo;
};

export type JobInfo = {
  id: string;
  title: string;
  schedule: string;
  prompt: string;
  session_id: string | null;
  session_mode: string;
  enabled: boolean;
  running?: boolean;
  last_run_at: string | null;
  next_run_at: string | null;
  created_at: string;
};

export type JobRun = {
  id: string;
  job_id: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  session_id: string | null;
  error: string | null;
  text: string | null;
};

export type ModelSettings = {
  configured: boolean;
  model: string;
  base_url: string;
  source: string;
};

export type BrowserTab = { id: string; url: string; title?: string; active?: boolean };

export type BrowserStatus = {
  view?: string;
  available: boolean;
  reason?: string;
  tools?: string[];
  source?: string;
  runtime?: string;
  started?: boolean;
  control?: "agent" | "human";
  reason_for_human?: string;
  activity?: { action: string; started_at: number };
  tabs?: BrowserTab[];
  active_tab?: string | null;
  busy?: boolean;
  last_error?: string;
  web?: { available: boolean; engines?: string[]; preferred?: string | null };
};

export type BrowserFrame = {
  started: boolean;
  busy?: boolean;
  frame_id?: string;
  tab?: string;
  url?: string;
  title?: string;
  control?: "agent" | "human";
  reason?: string;
  last_error?: string;
  viewport?: { width: number; height: number };
  mime?: string;
  data?: string;
  tabs?: BrowserTab[];
};

export type BrowserInput = {
  kind: "click" | "double_click" | "right_click" | "drag" | "move" | "scroll" | "type" | "insert" | "press" | "goto" | "back" | "forward" | "reload" | "select_tab";
  click_count?: number;
  x?: number;
  y?: number;
  x2?: number;
  y2?: number;
  steps?: number;
  dx?: number;
  dy?: number;
  text?: string;
  key?: string;
  url?: string;
  tab?: string;
};

export type NotificationItem = {
  id: string;
  kind: "permission" | "work_review" | "job_done" | "job_error" | "turn_error" | string;
  session_id: string | null;
  builder_id?: string;
  work_kind?: string;
  work_id?: string;
  revision?: number;
  title: string;
  body: string;
  created_at?: string;
  read: boolean;
  urgent?: boolean;
};

export type BuiltInTool = {
  id: string;
  group: string;
  title: string;
  blurb: string;
  default: string;
  policy: string;
  sensitive?: boolean;
};

const WEEKDAYS_ZH = ["日", "一", "二", "三", "四", "五", "六"];
const WEEKDAYS_EN = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function clockLabel(hour: string, minute: string): string {
  if (!/^\d+$/.test(hour) || !/^\d+$/.test(minute)) return "";
  return `${hour.padStart(2, "0")}:${minute.padStart(2, "0")}`;
}

export function formatLocalStamp(value: string, zone = getTimezone()): string {
  const iso = value.includes("T") ? value : value.replace(" ", "T");
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return value;
  return formatTime(iso, zone, false);
}

export function formatSchedule(expression: string, zone = getTimezone()): string {
  const text = (expression || "").trim();
  const en = isEnLocale();
  const every = text.match(/^every\s+(\d+)\s*([mhd])/i);
  if (every) {
    const n = Number(every[1]);
    const unit = every[2].toLowerCase();
    if (en) {
      if (unit === "h" && n === 1) return "Hourly";
      if (unit === "d" && n === 1) return "Daily";
      if (unit === "m") return n === 1 ? "Every minute" : `Every ${n} minutes`;
      if (unit === "h") return `Every ${n} hours`;
      return `Every ${n} days`;
    }
    if (unit === "h" && n === 1) return "每小时";
    if (unit === "d" && n === 1) return "每天";
    if (unit === "m") return n === 1 ? "每分钟" : `每 ${n} 分钟`;
    if (unit === "h") return `每 ${n} 小时`;
    return `每 ${n} 天`;
  }
  const at = text.match(/^at\s+(.+)$/i);
  if (at) {
    try {
      const stamp = formatLocalStamp(at[1].trim(), zone);
      return en ? `Once on ${stamp}` : `${stamp} 一次`;
    } catch {
      return text;
    }
  }
  const parts = text.split(/\s+/);
  if (parts.length === 5) {
    const [minute, hour, day, month, weekday] = parts;
    const time = clockLabel(hour, minute);
    if (day === "*" && month === "*" && weekday === "*" && time) {
      return en ? `Daily at ${time}` : `每天 ${time}`;
    }
    if (day === "*" && month === "*" && weekday !== "*" && time) {
      if (en) {
        const days = weekday
          .split(",")
          .map((item) => WEEKDAYS_EN[Number(item) % 7] || item)
          .join(", ");
        return `${days} at ${time}`;
      }
      const days = weekday
        .split(",")
        .map((item) => `周${WEEKDAYS_ZH[Number(item) % 7] || item}`)
        .join("、");
      return `${days} ${time}`;
    }
    if (day === "*" && month === "*" && weekday === "*" && hour === "*" && minute === "0") {
      return en ? "Hourly" : "每小时";
    }
  }
  return text;
}

export const TOOL_TITLES: Record<string, string> = {
  Bash: "运行处理脚本",
  BashOutput: "查看命令输出",
  KillShell: "停止命令",
  Read: "阅读文件",
  Write: "写入文件",
  Edit: "修改文件",
  MultiEdit: "批量修改文件",
  NotebookEdit: "修改笔记文件",
  Glob: "查找文件",
  Grep: "搜索内容",
  LS: "查看目录",
  ListWorkspace: "查看工作目录",
  ReadWorkspaceFile: "阅读文件",
  WriteWorkspaceFile: "写入文件",
  ReadSpreadsheet: "查看表格数据",
  ListSkills: "查看可用技能",
  ReadSkill: "阅读技能说明",
  CheckoutPersonalSkill: "读取技能草稿",
  SavePersonalSkill: "保存个人技能",
  Browser: "使用浏览器",
  BrowserExecute: "操作浏览器",
  SearchWeb: "联网搜索",
  WebSearch: "联网搜索",
  FetchWeb: "读取网页",
  WebFetch: "读取网页",
  Agent: "运行子任务",
  Task: "运行后台任务",
  AskUserQuestion: "向你确认选择",
  RequestUserInteraction: "填写交互表单",
  RequestFileAccess: "申请读取其他会话文件",
  InspectGrantedFiles: "查看已授权文件",
  CopyGrantedFile: "复制已授权文件到当前会话",
  ToolSearch: "查找可用工具",
  ManageMyWorkspace: "管理个人空间",
  ManageEnterprise: "管理企业配置",
  ListWorkTemplates: "查看成果流模板",
  OpenWork: "发起成果流确认",
  OpenSubOrder: "发起子成果流",
  SwitchWorkOrder: "切换成果流",
  SearchWorkLedger: "查找成果流",
  ReadArchivedWork: "查阅历史归档原件",
  ImportArchivedFiles: "导入归档原件",
  ListAvailableActions: "查看可用操作",
  ProposeWorkAction: "发起确认卡片",
  WorkTemplate: "查看模板要求",
  ReadWork: "查看当前成果流",
  PutWorkSlot: "提交步骤交付",
  CompleteWorkStep: "完成步骤并归档",
  CaptureWorkSlot: "读取外部业务数据",
  RefreshWorkSnapshot: "复查外部数据快照",
  SkipWorkStep: "提议跳过当前步骤",
  PrepareWorkAction: "准备外部变更预览",
  ConfirmWorkEvidence: "提交待确认交付",
  RedoWorkStep: "重做此步骤",
  CloseWorkStep: "调整成果流范围",
  RestoreWorkStep: "恢复步骤",
  ReconcileWorkEffect: "核对外部回执",
  PutWorkArtifact: "上传交付原件",
  ReadWorkFile: "读取成果流原件",
  RestoreWorkFile: "还原留档原件",
  ReadWorkHistory: "查看修订历史",
  ReadLampBoard: "查看模板草稿",
  ReadBoardMaterial: "阅读导入的模板材料",
  ApplyLampBoard: "编排成果流模板",
  ProposeTemplateDesign: "直达成果流模板设计台",
  UpsertLamp: "调整模板步骤",
  ReorderLamps: "调整模板顺序",
  RemoveLamp: "移除模板步骤",
  UpdateBoardMeta: "更新模板基础配置",
  ForgeSealedHandler: "配置步骤使用的连接器能力",
  TestSealedHandler: "试跑验证连接器能力",
  RunTemplateContractCheck: "运行模板发布体检",
  DraftStarterSkill: "起草模板配套技能",
  ListSealedLibrary: "查看企业连接器",
  SaveToSealedLibrary: "沉淀到企业连接器",
  AdoptSealedLibraryTool: "引入企业连接器能力",
  ListEnterpriseConnectors: "查看企业连接器",
  ListConnectorDirectory: "查看企业连接器目录",
  ListEnterpriseMcpCatalog: "查看企业 MCP 池",
  UpsertEnterpriseConnector: "配置企业连接器",
  RegisterConnectorMcpSource: "登记连接器 MCP 源",
  InspectConnectorMcpSource: "查看 MCP 源工具",
  ProbeConnector: "测试环境只读探针",
  SaveConnectorCapability: "保存连接器能力",
  BatchSaveConnectorCapabilities: "批量封装连接器能力",
  TestConnectorCapability: "试跑连接器能力",
  BindConnectorCapability: "绑定连接器能力",
  CheckCredentialSlot: "检查安全凭证状态",
  RequestCredentialSlot: "弹出安全凭证录入卡",
};

export const TOOL_TITLES_EN: Record<string, string> = {
  Bash: "Run script",
  BashOutput: "Read command output",
  KillShell: "Stop command",
  Read: "Read file",
  Write: "Write file",
  Edit: "Edit file",
  MultiEdit: "Edit files",
  NotebookEdit: "Edit notebook",
  Glob: "Find files",
  Grep: "Search content",
  LS: "List folder",
  ListWorkspace: "List workspace",
  ReadWorkspaceFile: "Read file",
  WriteWorkspaceFile: "Write file",
  ReadSpreadsheet: "Read spreadsheet",
  ListSkills: "List available skills",
  ReadSkill: "Read skill guide",
  CheckoutPersonalSkill: "Load skill draft",
  SavePersonalSkill: "Save personal skill",
  Browser: "Use browser",
  BrowserExecute: "Use browser",
  SearchWeb: "Search web",
  WebSearch: "Search web",
  FetchWeb: "Fetch web page",
  WebFetch: "Fetch web page",
  Agent: "Run subtask",
  Task: "Run background task",
  AskUserQuestion: "Ask for your choice",
  RequestUserInteraction: "Fill interactive form",
  RequestFileAccess: "Request cross-session file access",
  InspectGrantedFiles: "Inspect granted files",
  CopyGrantedFile: "Copy granted file to session",
  ToolSearch: "Search available tools",
  ManageMyWorkspace: "Manage personal workspace",
  ManageEnterprise: "Manage enterprise settings",
  ListWorkTemplates: "Browse resultflow templates",
  OpenWork: "Propose new resultflow",
  OpenSubOrder: "Start child resultflow",
  SwitchWorkOrder: "Switch resultflow",
  SearchWorkLedger: "Find resultflows",
  ReadArchivedWork: "Read archived resultflow",
  ImportArchivedFiles: "Import archived files",
  ListAvailableActions: "List available actions",
  ProposeWorkAction: "Propose confirmation card",
  WorkTemplate: "Inspect template requirements",
  ReadWork: "View current resultflow",
  PutWorkSlot: "Submit step deliverable",
  CompleteWorkStep: "Complete step & archive",
  CaptureWorkSlot: "Read external business data",
  RefreshWorkSnapshot: "Recheck external snapshot",
  SkipWorkStep: "Propose skipping step",
  PrepareWorkAction: "Prepare external change preview",
  ConfirmWorkEvidence: "Submit deliverable for review",
  RedoWorkStep: "Redo step",
  CloseWorkStep: "Adjust resultflow scope",
  RestoreWorkStep: "Restore step",
  ReconcileWorkEffect: "Verify external receipt",
  PutWorkArtifact: "Upload deliverable file",
  ReadWorkFile: "Read resultflow file",
  RestoreWorkFile: "Restore archived file",
  ReadWorkHistory: "View revision history",
  ReadLampBoard: "Inspect template draft",
  ReadBoardMaterial: "Read uploaded reference material",
  ApplyLampBoard: "Update full template draft",
  ProposeTemplateDesign: "Open template studio",
  UpsertLamp: "Edit template step",
  ReorderLamps: "Reorder template steps",
  RemoveLamp: "Remove template step",
  UpdateBoardMeta: "Update template metadata",
  ForgeSealedHandler: "Configure step connector capability",
  TestSealedHandler: "Test connector capability",
  RunTemplateContractCheck: "Run publish readiness check",
  DraftStarterSkill: "Draft companion skill",
  ListSealedLibrary: "List enterprise connectors",
  SaveToSealedLibrary: "Save to enterprise connectors",
  AdoptSealedLibraryTool: "Adopt enterprise connector capability",
  ListEnterpriseConnectors: "List enterprise connectors",
  ListConnectorDirectory: "Browse connector directory",
  ListEnterpriseMcpCatalog: "Browse enterprise MCP pool",
  UpsertEnterpriseConnector: "Save enterprise connector",
  RegisterConnectorMcpSource: "Register connector MCP source",
  InspectConnectorMcpSource: "Inspect MCP source tools",
  ProbeConnector: "Probe test endpoint",
  SaveConnectorCapability: "Save connector capability",
  BatchSaveConnectorCapabilities: "Batch save capabilities",
  TestConnectorCapability: "Test connector capability",
  BindConnectorCapability: "Bind connector capability",
  CheckCredentialSlot: "Check credential status",
  RequestCredentialSlot: "Prompt for secure credentials",
};

export function toolTitle(name: string): string {
  const short = name.includes("__") ? name.split("__").pop() || name : name;
  const table = isEnLocale() ? TOOL_TITLES_EN : TOOL_TITLES;
  if (table[short]) return table[short];
  if (table[name]) return table[name];
  return short.replace(/[_-]+/g, " ");
}

export function cleanDisplayPath(raw: string): string {
  const sharedPrefix = isEnLocale() ? "Shared Library/" : "共享资料库/";
  return String(raw || "")
    .replace(/\/(?:private\/)?(?:Users|home|var|tmp)\/[^\s"'<>]*?\/sessions\/[a-f0-9-]+\//gi, "")
    .replace(/\/pulla\/sessions\/[a-f0-9-]+\//gi, "")
    .replace(/\/(?:private\/)?(?:Users|home|var|tmp)\/[^\s"'<>]*?\/shared\//gi, sharedPrefix)
    .replace(/\/pulla\/files\//gi, sharedPrefix);
}

export function summarizeArgs(args?: Record<string, unknown> | null): string {
  if (!args) return "";
  const intent = args.intent ?? args.title;
  if (typeof intent === "string" && intent.trim()) return intent.trim().slice(0, 80);
  const query = args.query ?? args.pattern ?? args.url;
  if (typeof query === "string" && query.trim()) {
    const q = query.trim();
    if (q.startsWith("select:")) return "";
    return q.slice(0, 90);
  }
  const lamp = args.lamp as Record<string, unknown> | undefined;
  if (lamp && typeof lamp === "object" && typeof lamp.label === "string" && lamp.label.trim()) {
    const text = lamp.label.trim();
    return isEnLocale() ? `"${text}"` : `「${text}」`;
  }
  const label = args.label ?? args.filename ?? args.step ?? args.name;
  if (typeof label === "string" && label.trim()) return label.trim().slice(0, 80);
  const path = args.path ?? args.file_path ?? args.filePath ?? args.glob;
  if (typeof path === "string" && path.trim()) return cleanDisplayPath(path.trim()).slice(0, 100);
  const command = args.command ?? args.cmd ?? args.script;
  if (typeof command === "string" && command.trim()) return cleanDisplayPath(command.trim()).slice(0, 100);
  return "";
}

export type CommandAllow = {
  id: string;
  tool: string;
  pattern: string;
  label: string;
};

// ---- 需求 6：模型预设（企业默认 + 个人覆盖 + 会话切换） ----
export type ModelScope = "enterprise" | "personal";
export type ModelTier = "" | "haiku" | "sonnet" | "opus" | "reasoning" | "fast";
export type ModelEffort = "" | "low" | "medium" | "high" | "xhigh" | "max";
export type ModelTestResult = {
  ok: boolean;
  latency_ms: number | null;
  status: number | null;
  message: string;
  tested_at?: string;
};
export type ModelPreset = {
  connection_id: string;
  connection_name: string;
  id: string;
  scope: ModelScope;
  name: string;
  provider: string;
  provider_label: string;
  base_url: string;
  model: string;
  tier: ModelTier;
  effort: ModelEffort;
  has_key: boolean;
  last_test?: ModelTestResult | null;
};
export type ModelConnection = {
  id: string; scope: ModelScope; name: string; provider: string; base_url: string; has_key: boolean; models: ModelPreset[];
};
export type ModelConnectionInput = ModelPresetInput & { models: { id?: string; name: string; model: string; tier: ModelTier; effort: ModelEffort }[] };
export type ModelLayer = Record<Exclude<ModelTier, "">, string | null> & {
  connections: ModelConnection[];
  presets: ModelPreset[];
  default: string | null;
  reasoning: string | null;
  fast: string | null;
};
export type ResolvedModel = ModelSettings & {
  layer?: string;
  preset_id?: string | null;
  preset_name?: string;
  connection_name?: string;
  fallback?: string;
};
export type ModelsOverview = {
  enterprise: ModelLayer;
  personal: ModelLayer;
  resolved: ResolvedModel;
  env: { model: string; base_url: string } | null;
  tiers: Exclude<ModelTier, "">[];
  effort_levels: Exclude<ModelEffort, "">[];
  can_edit_enterprise: boolean;
  providers: { id: string; label: string }[];
};
export type ModelChoice = { connection_id?: string; connection_name?: string; id: string; label: string; model: string; scope: string; tier: ModelTier };
export type ModelPresetInput = {
  name?: string;
  provider?: string;
  base_url?: string;
  model?: string;
  tier?: ModelTier;
  api_key?: string;
  clear_key?: boolean;
};

export const modelApi = {
  saveConnection: (scope: ModelScope, payload: ModelConnectionInput, id?: string) =>
    request<ModelConnection>(`/api/settings/models/${scope}/connections${id ? '/' + encodeURIComponent(id) : ''}`, { method: id ? "PUT" : "POST", body: JSON.stringify(payload) }),
  removeConnection: (scope: ModelScope, id: string) =>
    request<{ ok: boolean }>(`/api/settings/models/${scope}/connections/${encodeURIComponent(id)}`, { method: "DELETE" }),
  discover: (payload: Record<string, string>) => request<{ models: { id: string; name: string }[]; message: string }>("/api/settings/models/discover", { method: "POST", body: JSON.stringify(payload) }),
  overview: () => request<ModelsOverview>("/api/settings/models"),
  choices: () => request<{ choices: ModelChoice[]; resolved: ResolvedModel }>("/api/settings/models/choices"),
  create: (scope: ModelScope, payload: ModelPresetInput) =>
    request<ModelPreset>(`/api/settings/models/${scope}/presets`, { method: "POST", body: JSON.stringify(payload) }),
  update: (scope: ModelScope, id: string, payload: ModelPresetInput) =>
    request<ModelPreset>(`/api/settings/models/${scope}/presets/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(payload) }),
  remove: (scope: ModelScope, id: string) =>
    request<{ ok: boolean }>(`/api/settings/models/${scope}/presets/${encodeURIComponent(id)}`, { method: "DELETE" }),
  setSlots: (scope: ModelScope, slots: Partial<Record<"default" | Exclude<ModelTier, "">, string | null>>) =>
    request<ModelLayer>(`/api/settings/models/${scope}`, { method: "PUT", body: JSON.stringify(slots) }),
  test: (payload: { preset_id?: string; base_url?: string; model?: string; api_key?: string }) =>
    request<ModelTestResult>("/api/settings/models/test", { method: "POST", body: JSON.stringify(payload) }),
  setSessionModel: (sessionId: string, preset: string) =>
    request<ChatSessionDetail & { model_preset?: string | null; model?: ResolvedModel }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/model`,
      { method: "PUT", body: JSON.stringify({ preset }) },
    ),
};

// ---- 「我的文件」: account library (accounts/<actor>/shared) and session folders ----
export type AccountFileItem = WorkspaceFile & { readonly?: boolean; shared?: boolean };
export type UsagePart = { files: number; bytes: number; count?: number };
export type AccountFilesOverview = {
  account_dir: string;
  shared: UsagePart;
  browser_state: UsagePart;
  browser_cache: UsagePart;
  browser?: UsagePart; // alias of browser_state (login state only)
  env_cache: UsagePart;
  container?: { bytes: number };
  total: UsagePart;
  sessions_total?: UsagePart;
  max_file: number;
  sessions: { id: string; title: string; updated_at?: string; files: number; bytes: number; in_account: boolean }[];
};

function sharedPath(path: string) {
  return path.split("/").map(encodeURIComponent).join("/");
}

export const filesApi = {
  overview: () => request<AccountFilesOverview>("/api/files"),
  listShared: (subdir = "") =>
    request<{ files: AccountFileItem[] }>(`/api/files/shared${subdir ? `?subdir=${encodeURIComponent(subdir)}` : ""}`),
  readShared: (path: string) => request<WorkspaceFileContent>(`/api/files/shared/${sharedPath(path)}`),
  deleteShared: (path: string) =>
    request<{ ok: boolean; path: string }>(`/api/files/shared/${sharedPath(path)}`, { method: "DELETE" }),
  mkdirShared: (path: string) =>
    request<{ path: string }>("/api/files/shared-mkdir", { method: "POST", body: JSON.stringify({ path }) }),
  uploadShared: (file: File, path?: string) => {
    const body = new FormData();
    body.append("file", file);
    if (path) body.append("path", path);
    return request<{ path: string; size: number }>("/api/files/shared", { method: "POST", body });
  },
  importFromSession: (sessionId: string, path: string, dest = "") =>
    request<{ path: string; kind: string }>("/api/files/shared-import", {
      method: "POST",
      body: JSON.stringify({ session_id: sessionId, path, dest }),
    }),
  downloadShared: async (path: string) => {
    const response = await fetch(`/api/files/shared/${sharedPath(path)}?download=1`, { headers: authHeaders() });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error((data as { error?: string }).error || msg(`下载失败（${response.status}）`, `Download failed (${response.status})`));
    }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = path.split("/").pop() || "download";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  },
};

export function formatBytes(n?: number | null): string {
  const v = Number(n || 0);
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  if (v < 1024 * 1024 * 1024) return `${(v / 1024 / 1024).toFixed(1)} MB`;
  return `${(v / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

export type SessionFolder = { id: string; name: string; created_at?: string };

export type SessionUsage = {
  input_tokens?: number;
  output_tokens?: number;
  cache_tokens?: number;
  turn_input_tokens?: number;
  turn_output_tokens?: number;
  turn_cache_tokens?: number;
  context_tokens?: number | null;
  context_source?: string;
  context_limit?: number;
  ratio?: number | null;
  turns?: number;
  compacted_at?: string;
};

// 需求 12：云电脑（单账号容器）状态与账号环境变量。变量值只写不读。
export type CloudEnvVar = { name: string; set: boolean; updated_at?: string };
export type CloudContainer = {
  state: "running" | "sleeping" | "restarting" | "missing" | "unavailable" | string;
  state_label: string;
  name?: string;
  image?: string;
  image_present?: boolean;
  context?: string;
  started_at?: string;
  idle_seconds?: number;
  busy?: boolean;
  docker_available?: boolean;
  docker_version?: string;
  docker_error?: string;
  disk?: {
    shared: UsagePart;
    sessions_total: UsagePart;
    browser_state: UsagePart;
    browser_cache: UsagePart;
    env_cache: UsagePart;
    container_bytes: number;
    total: UsagePart;
  };
};
export type LocalRuntimeInfo = {
  mode: "local";
  state: string;
  state_label: string;
  python_version: string;
  python_executable: string;
  platform: string;
  data_dir: string;
  uv_available?: boolean;
  disk?: CloudContainer["disk"];
};
export type CloudStatus = {
  mode: "local" | "docker";
  enabled: boolean;
  enable_hint?: string;
  container: CloudContainer | null;
  local?: LocalRuntimeInfo | null;
  env: CloudEnvVar[];
};

export type CloudPythonPackage = { name: string; version: string; user: boolean };
export type CloudPythonStatus = {
  mode: "local" | "docker";
  available: boolean;
  running: boolean;
  state?: string;
  reason?: string;
  python_version: string;
  packages: CloudPythonPackage[];
  user_count: number;
  total_count: number;
  installed?: string[];
  reset?: boolean;
};

export const cloudApi = {
  status: () => request<CloudStatus>("/api/runtime/container"),
  action: (action: "start" | "sleep" | "restart") =>
    request<CloudStatus>(`/api/runtime/container/${action}`, { method: "POST" }),
  putEnv: (name: string, value: string) =>
    request<{ env: CloudEnvVar[] }>(`/api/runtime/env/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify({ value }),
    }),
  deleteEnv: (name: string) =>
    request<{ env: CloudEnvVar[] }>(`/api/runtime/env/${encodeURIComponent(name)}`, { method: "DELETE" }),
  pythonStatus: () => request<CloudPythonStatus>("/api/runtime/python"),
  installPython: (packages: string[]) =>
    request<CloudPythonStatus>("/api/runtime/python/install", {
      method: "POST",
      body: JSON.stringify({ packages }),
    }),
  resetPython: () => request<CloudPythonStatus>("/api/runtime/python/reset", { method: "POST", body: "{}" }),
};
