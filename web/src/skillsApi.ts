/** Folder skills, fork, import/export, make-skill and review. Kept apart from api.ts to avoid edit conflicts. */
import { getToken } from "./api";
import { t } from "./i18n";

export type SkillFile = { path: string; size: number; updated_at?: string };

export type SkillSubmission = {
  id: string;
  actor: string;
  name: string;
  target_name: string;
  base_version: number | null;
  title: string;
  description: string;
  note: string;
  status: "pending" | "approved" | "rejected" | "withdrawn";
  review_note: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  published_version: number | null;
  created_at: string;
  current_version?: number | null;
  stale?: boolean;
  body?: string;
  files?: SkillFile[];
};

export type SkillDetail = {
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
  unavailable?: boolean;
  reason?: string;
  files: SkillFile[];
  editable: boolean;
  submissions: SkillSubmission[];
  skipped?: { path: string; reason: string }[];
};

export type SkillFileContent = { path: string; text: boolean; content: string; size: number };

export type SkillDraft = {
  name: string;
  title: string;
  description: string;
  body: string;
  source: "model" | "template";
  warning: string;
  session_id: string;
};

function headers(json = true): Headers {
  const h = new Headers();
  const token = getToken();
  if (token) h.set("Authorization", `Bearer ${token}`);
  if (json) h.set("Content-Type", "application/json");
  return h;
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const isForm = init.body instanceof FormData;
  const response = await fetch(path, { ...init, headers: headers(!isForm), credentials: "same-origin" });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error((data as { error?: string }).error || t("skill.errRequestFailed", { status: response.status }));
  return data as T;
}

async function download(path: string, filename: string) {
  const response = await fetch(path, { headers: headers(false), credentials: "same-origin" });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error((data as { error?: string }).error || t("skill.errDownloadFailed", { status: response.status }));
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

const enc = encodeURIComponent;
const encPath = (p: string) => p.split("/").map(enc).join("/");

export const skillsApi = {
  enterpriseDetail: (name: string) => call<SkillDetail>(`/api/enterprise/skills/${enc(name)}`),
  readEnterpriseFile: (name: string, path: string, version?: number | null) =>
    call<SkillFileContent>(`/api/enterprise/skills/${enc(name)}/files/${encPath(path)}${version ? `?version=${version}` : ""}`),
  detail: (name: string) => call<SkillDetail>(`/api/skills/${enc(name)}/detail`),
  readFile: (name: string, path: string) => call<SkillFileContent>(`/api/skills/${enc(name)}/files/${encPath(path)}`),
  putFile: (name: string, path: string, content: string) =>
    call<SkillDetail>(`/api/skills/${enc(name)}/files/${encPath(path)}`, { method: "PUT", body: JSON.stringify({ content }) }),
  deleteFile: (name: string, path: string) =>
    call<SkillDetail>(`/api/skills/${enc(name)}/files/${encPath(path)}`, { method: "DELETE" }),
  save: (name: string, body: string, title = "") =>
    call<SkillDetail>(`/api/skills/${enc(name)}`, { method: "PUT", body: JSON.stringify({ body, title }) }),
  create: (payload: { name: string; body: string; title?: string; description?: string }) =>
    call<SkillDetail>(`/api/skills`, { method: "POST", body: JSON.stringify(payload) }),
  fork: (name: string, payload: { new_name?: string; version?: number; overwrite?: boolean } = {}) =>
    call<SkillDetail>(`/api/skills/${enc(name)}/fork`, { method: "POST", body: JSON.stringify(payload) }),
  forkToSession: (name: string, sessionId: string) =>
    call<{ ok: boolean; path: string }>(`/api/skills/${enc(name)}/fork`, {
      method: "POST",
      body: JSON.stringify({ target: "workspace", session_id: sessionId }),
    }),
  importZip: (file: File, name = "", overwrite = false) => {
    const form = new FormData();
    form.append("file", file);
    if (name) form.append("name", name);
    if (overwrite) form.append("overwrite", "1");
    return call<SkillDetail>(`/api/skills/import`, { method: "POST", body: form });
  },
  importGit: (payload: { url: string; ref?: string; subdir?: string; name?: string; overwrite?: boolean }) =>
    call<SkillDetail>(`/api/skills/import-git`, { method: "POST", body: JSON.stringify(payload) }),
  exportZip: (name: string) => download(`/api/skills/${enc(name)}/export`, `${name}.zip`),
  exportEnterprise: (name: string, version?: number) =>
    download(`/api/enterprise/skills/${enc(name)}/export${version ? `?version=${version}` : ""}`, `${name}${version ? `-v${version}` : ""}.zip`),
  makeSkill: (sessionId: string, payload: { hint?: string; title?: string; name?: string } = {}) =>
    call<SkillDraft>(`/api/sessions/${enc(sessionId)}/make-skill`, { method: "POST", body: JSON.stringify(payload) }),
  submit: (name: string, note = "", targetName = "") =>
    call<SkillSubmission>(`/api/skills/${enc(name)}/submit`, { method: "POST", body: JSON.stringify({ note, target_name: targetName }) }),
  mySubmissions: () => call<{ submissions: SkillSubmission[] }>(`/api/skill-submissions`),
  submission: (id: string) => call<SkillSubmission>(`/api/skill-submissions/${enc(id)}`),
  withdraw: (id: string) => call<SkillSubmission>(`/api/skill-submissions/${enc(id)}/withdraw`, { method: "POST", body: "{}" }),
  reviewQueue: (status = "pending") => call<{ submissions: SkillSubmission[] }>(`/api/enterprise/skill-submissions?status=${enc(status)}`),
  approve: (id: string, note = "") =>
    call<SkillSubmission>(`/api/enterprise/skill-submissions/${enc(id)}/approve`, { method: "POST", body: JSON.stringify({ note }) }),
  reject: (id: string, note = "") =>
    call<SkillSubmission>(`/api/enterprise/skill-submissions/${enc(id)}/reject`, { method: "POST", body: JSON.stringify({ note }) }),
  usage: (scope: "mine" | "enterprise" = "mine") =>
    call<{ items: { name: string; usage_count: number; unique_actors: number; last_used_at: string | null }[]; scope: string }>(
      `/api/skills/usage?scope=${enc(scope)}`,
    ),
};

export function submissionLabel(status: string): string {
  const map: Record<string, string> = {
    pending: t("skill.subPending"),
    approved: t("skill.subApproved"),
    rejected: t("skill.subRejected"),
    withdrawn: t("skill.subWithdrawn"),
  };
  return map[status] || status;
}
