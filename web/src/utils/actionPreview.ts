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
  rawValue?: string;
  unit?: string;
  content?: string;
  sourceOrigin?: string;
  sourceLabel?: string;
}

export interface ActionPreviewLabels {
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
  fieldLabels?: Record<string, string>;
  optionLabels?: Record<string, string>;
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
  const payload = prepared.after && prepared.change
    ? { ...prepared.change, ...prepared.after }
    : prepared.after ?? prepared.change ?? prepared.proposal ?? prepared;
  if (payload && typeof payload === "object") {
    // Parameter declarations supply order and labels, never a filter on the proposal.
    const fields = new Map<string, Record<string, any>>();
    if (Array.isArray(prepared.parameters)) {
      for (const field of prepared.parameters) {
        if (field && Object.hasOwn(payload, field.name)) fields.set(field.name, field);
      }
    }
    for (const key of Object.keys(payload)) {
      if (!fields.has(key)) fields.set(key, {});
    }
    for (const [key, field] of fields) {
      const value = payload[key];
      const src = resolvedSources?.[key];
      const rawText = typeof value === "string" ? value : JSON.stringify(value);
      const fieldOptionLabels =
        field.option_labels && typeof field.option_labels === "object"
          ? (field.option_labels as Record<string, string>)
          : undefined;
      const mappedValue =
        typeof value === "string"
          ? (fieldOptionLabels?.[value] ?? labels.optionLabels?.[value] ?? value)
          : rawText;
      const row: ActionPreviewRow = {
        name: key,
        label: field.label || labels.fieldLabels?.[key] || key,
        value: mappedValue,
      };
      if (mappedValue !== rawText) row.rawValue = rawText;
      if (field.type === "file" && typeof value?.filename === "string") {
        row.value = value.filename;
        row.content = value.content;
      }
      if (field.unit) row.unit = String(field.unit);
      if (src?.origin) row.sourceOrigin = src.origin;
      const sourceLabel = formatSourceLabel(src, labels);
      if (sourceLabel) row.sourceLabel = sourceLabel;
      rows.push(row);
    }
  }
  if (!rows.length && prepared.summary)
    rows.push({ label: labels.summary, value: String(prepared.summary) });
  return rows;
}
