export interface ParameterSource {
  origin: "proposal" | "slot_files" | "slot_data" | "scope" | "const" | "default" | "unknown" | string;
  step?: string;
  step_label?: string;
  filename?: string;
  field?: string;
  key?: string;
  overrode_scope?: unknown;
  scope_key?: string;
}

export interface ActionPreviewRow {
  name?: string;
  label: string;
  value: string;
  unit?: string;
  content?: string;
  sourceOrigin?: string;
  sourceLabel?: string;
}

export interface ActionPreviewLabels {
  targetKey: string;
  comment: string;
  status: string;
  assignee: string;
  summary: string;
  sourceProposal: string;
  sourceProposalOverrodeScope?: (orig: string) => string;
  sourceSlotFile: (filename: string) => string;
  sourceSlotFileGeneric: string;
  sourceSlotData: (step: string) => string;
  sourceScope: string;
  sourceConst: string;
  sourceDefault?: string;
  sourceUnknown?: string;
}

export function formatSourceLabel(
  src: ParameterSource | undefined,
  labels: ActionPreviewLabels,
): string | undefined {
  if (!src || !src.origin) return undefined;
  switch (src.origin) {
    case "proposal":
      if (
        src.overrode_scope !== undefined &&
        src.overrode_scope !== null &&
        String(src.overrode_scope).trim() !== "" &&
        labels.sourceProposalOverrodeScope
      ) {
        return labels.sourceProposalOverrodeScope(String(src.overrode_scope));
      }
      return labels.sourceProposal;
    case "slot_files":
      return src.filename
        ? labels.sourceSlotFile(src.filename)
        : labels.sourceSlotFileGeneric;
    case "slot_data":
      return labels.sourceSlotData(src.step_label || src.step || "");
    case "scope":
      return labels.sourceScope;
    case "const":
      return labels.sourceConst;
    case "default":
      return labels.sourceDefault;
    case "unknown":
      return labels.sourceUnknown;
    default:
      return undefined;
  }
}

export function buildActionPreviewRows(
  prepared: Record<string, any> | undefined,
  sources: Record<string, ParameterSource> | undefined,
  labels: ActionPreviewLabels,
): ActionPreviewRow[] {
  if (!prepared || typeof prepared !== "object") return [];
  const resolvedSources =
    sources ??
    (prepared.field_sources && typeof prepared.field_sources === "object"
      ? (prepared.field_sources as Record<string, ParameterSource>)
      : undefined);
  const rows: ActionPreviewRow[] = [];
  if (Array.isArray(prepared.parameters)) {
    for (const field of prepared.parameters) {
      if (!Object.hasOwn(prepared.after || {}, field.name)) continue;
      const value = prepared.after[field.name];
      const src = resolvedSources?.[field.name];
      const sourceLabel = formatSourceLabel(src, labels);
      const unit = field.unit ? String(field.unit) : undefined;
      const row: ActionPreviewRow =
        field.type === "file"
          ? {
              name: field.name,
              label: field.label,
              value: value?.filename ?? "",
              content: value?.content,
            }
          : {
              name: field.name,
              label: field.label,
              value: typeof value === "string" ? value : JSON.stringify(value),
            };
      if (unit) row.unit = unit;
      if (src?.origin) row.sourceOrigin = src.origin;
      if (sourceLabel) row.sourceLabel = sourceLabel;
      rows.push(row);
    }
    return rows;
  }
  const change =
    prepared.change && typeof prepared.change === "object"
      ? prepared.change
      : prepared;
  if (prepared.key)
    rows.push({ label: labels.targetKey, value: String(prepared.key) });
  if (change.comment)
    rows.push({ label: labels.comment, value: String(change.comment) });
  if (change.status)
    rows.push({ label: labels.status, value: String(change.status) });
  if (change.assignee)
    rows.push({ label: labels.assignee, value: String(change.assignee) });
  if (!rows.length && prepared.after && typeof prepared.after === "object") {
    for (const [key, value] of Object.entries(prepared.after)) {
      const src = resolvedSources?.[key];
      const sourceLabel = formatSourceLabel(src, labels);
      const row: ActionPreviewRow = {
        name: key,
        label: key,
        value: typeof value === "string" ? value : JSON.stringify(value),
      };
      if (src?.origin) row.sourceOrigin = src.origin;
      if (sourceLabel) row.sourceLabel = sourceLabel;
      rows.push(row);
    }
  }
  if (!rows.length && prepared.summary)
    rows.push({ label: labels.summary, value: String(prepared.summary) });
  return rows;
}
