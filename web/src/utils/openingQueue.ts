import type { OpeningInput, WorkCard } from "../workApi";

export type OpeningChangeKey =
  | "session"
  | "template"
  | "version"
  | "visibility"
  | "intent"
  | "scope"
  | "files"
  | "continues"
  | "route"
  | "goal"
  | "steps"
  | "checkpoints"
  | "impact"
  | "mode";

export interface OpeningSnapshot {
  sid: string;
  kind: string;
  version: string;
  visibility: string;
  intent: string;
  scope: string;
  files: string;
  continues: string;
  route: string;
  goal: string;
  steps: string;
  checkpoints: string;
  impact: string;
  mode: boolean;
}

function stableJson(value: unknown): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(stableJson).join(",")}]`;
  const entries = Object.entries(value as Record<string, unknown>)
    .filter(([, v]) => v !== undefined)
    .sort(([a], [b]) => a.localeCompare(b));
  return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${stableJson(v)}`).join(",")}}`;
}

function normalizedScope(scope: Record<string, unknown> | undefined): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(scope || {})) {
    if (v === undefined || v === "") continue;
    // route & goal are tracked separately on the resolved preview so transient scope.route/goal
    // defaults don't produce false diffs when the resolved route/goal is unchanged.
    if (k === "route" || k === "goal") continue;
    out[k] = typeof v === "string" ? v.trim() : v;
  }
  return out;
}

function normalizedList(items?: string[] | null): string[] {
  return [...(items || [])].map((v) => String(v)).sort();
}

export function buildOpeningSnapshot(
  sid: string,
  input: OpeningInput,
  useAssistant: boolean,
  preview?: WorkCard | null,
  card?: WorkCard | null,
): OpeningSnapshot {
  const steps = preview?.steps || [];
  const stepExpected: Record<string, string[]> = {};
  for (const stepId of steps) {
    const reqs = preview?.expected_files?.[stepId];
    if (reqs?.length) stepExpected[stepId] = [...reqs];
  }
  const optionalSteps = (preview?.optional_steps || []).filter((id) => steps.includes(id));
  const confirmSteps = (preview?.confirm_steps || []).filter((id) => steps.includes(id));
  const actionSteps = (preview?.action_steps || []).filter((id) => steps.includes(id));
  const capabilities = (preview?.capability_sources || [])
    .filter((c) => !steps.length || steps.includes(c.step))
    .map((c) => [
      c.step || "",
      c.kind || "",
      c.handler || "",
      c.system || "",
      c.title || "",
      c.connector_tool || "",
    ])
    .sort((a, b) => a.join("|").localeCompare(b.join("|")));

  const version = preview?.version ?? card?.version;
  const visibility = preview?.visibility ?? card?.visibility ?? "";
  const workspaceFiles = card?.workspace_files ?? preview?.workspace_files ?? [];

  return {
    sid: sid || "",
    kind: input.kind || "",
    version: version != null ? String(version) : "",
    visibility: String(visibility),
    intent: (input.intent || "").trim(),
    scope: stableJson(normalizedScope(input.scope)),
    files: stableJson(normalizedList(workspaceFiles)),
    continues: stableJson([
      input.continues || "",
      input.continues_kind || "",
      Boolean(input.allow_new_from_active),
    ]),
    route: preview?.route_type || String(input.scope?.route || ""),
    goal: preview?.goal || String(input.scope?.goal || ""),
    steps: stableJson([steps, optionalSteps, stepExpected]),
    checkpoints: stableJson([normalizedList(confirmSteps), normalizedList(actionSteps)]),
    impact: stableJson(capabilities),
    mode: Boolean(useAssistant),
  };
}

export function diffOpeningSnapshots(
  before: OpeningSnapshot,
  after: OpeningSnapshot,
): OpeningChangeKey[] {
  const keys: OpeningChangeKey[] = [];
  if (before.sid !== after.sid) keys.push("session");
  if (before.kind !== after.kind) keys.push("template");
  if (before.version !== after.version) keys.push("version");
  if (before.visibility !== after.visibility) keys.push("visibility");
  if (before.intent !== after.intent) keys.push("intent");
  if (before.scope !== after.scope) keys.push("scope");
  if (before.files !== after.files) keys.push("files");
  if (before.continues !== after.continues) keys.push("continues");
  if (before.route !== after.route) keys.push("route");
  if (before.goal !== after.goal) keys.push("goal");
  if (before.steps !== after.steps) keys.push("steps");
  if (before.checkpoints !== after.checkpoints) keys.push("checkpoints");
  if (before.impact !== after.impact) keys.push("impact");
  if (before.mode !== after.mode) keys.push("mode");
  return keys;
}

export interface GoalOption {
  value: string;
  label: string;
}

export function buildGoalOptions(preview?: WorkCard | null): GoalOption[] {
  if (!preview) return [];
  const routeType = preview.route_type || "";
  const routeSteps = preview.routes?.[routeType] || preview.steps || [];
  const seen = new Set<string>(routeType ? [routeType] : []);
  const options: GoalOption[] = [];
  for (const choice of preview.choices || []) {
    if (!choice?.value || seen.has(choice.value)) continue;
    if (routeSteps.length && !routeSteps.includes(choice.value)) continue;
    seen.add(choice.value);
    options.push({ value: choice.value, label: choice.label || preview.labels?.[choice.value] || choice.value });
  }
  const currentGoal = preview.goal || "";
  if (currentGoal && !seen.has(currentGoal)) {
    const valid =
      routeSteps.includes(currentGoal) ||
      (preview.steps || []).includes(currentGoal) ||
      Boolean(preview.labels?.[currentGoal]);
    if (valid) {
      options.push({
        value: currentGoal,
        label: preview.labels?.[currentGoal] || currentGoal,
      });
    }
  }
  return options;
}
