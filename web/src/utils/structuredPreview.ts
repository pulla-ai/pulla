/**
 * Business-agnostic, structure-driven preview helpers shared by Web and MCP Apps
 * confirmation cards. Inspects only data shape (arrays, records, objects, text)
 * with zero domain or field-name heuristics.
 */

export const DEFAULT_PAGE_SIZE = 20;
export const MAX_PREVIEW_COLUMNS = 12;
export const MAX_SCHEMA_SCAN_ROWS = 20_000;
export const MAX_RAW_CHARS = 40_000;
const LONG_TEXT_THRESHOLD = 360;
const LONG_TEXT_LINES = 6;
const MAX_JSON_PARSE_CHARS = 8 * 1024 * 1024;

export interface RecordsPreview {
  kind: "records";
  total: number;
  columns: string[];
  totalColumns: number;
  rows: Record<string, unknown>[];
  raw: unknown;
}

export interface ListPreview {
  kind: "list";
  total: number;
  items: unknown[];
  raw: unknown;
}

export interface ObjectPreview {
  kind: "object";
  totalKeys: number;
  entries: [string, unknown][];
  raw: unknown;
}

export interface LongTextPreview {
  kind: "long_text";
  length: number;
  excerpt: string;
  raw: string;
}

export interface ScalarPreview {
  kind: "scalar";
  text: string;
}

export type StructuredPreview =
  | RecordsPreview
  | ListPreview
  | ObjectPreview
  | LongTextPreview
  | ScalarPreview;

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return Boolean(v) && typeof v === "object" && !Array.isArray(v);
}

export function extractPreparedPayload(
  prepared: Record<string, any> | undefined,
): Record<string, unknown> {
  if (!prepared || typeof prepared !== "object") return {};
  const payload =
    prepared.after && prepared.change
      ? { ...prepared.change, ...prepared.after }
      : prepared.after ?? prepared.change ?? prepared.proposal ?? prepared;
  return isPlainObject(payload) ? payload : {};
}

function tryParseStructuredJson(text: string): unknown | undefined {
  if (text.length > MAX_JSON_PARSE_CHARS) return undefined;
  const trimmed = text.trim();
  if (
    !(
      (trimmed.startsWith("[") && trimmed.endsWith("]")) ||
      (trimmed.startsWith("{") && trimmed.endsWith("}"))
    )
  ) {
    return undefined;
  }
  try {
    const parsed = JSON.parse(trimmed);
    if (Array.isArray(parsed) || isPlainObject(parsed)) return parsed;
  } catch {
    return undefined;
  }
  return undefined;
}

function extractColumns(rows: unknown[]): { columns: string[]; totalColumns: number } {
  const limit = Math.min(rows.length, MAX_SCHEMA_SCAN_ROWS);
  const counts = new Map<string, number>();
  const order: string[] = [];

  for (let i = 0; i < limit; i++) {
    const row = rows[i];
    if (!isPlainObject(row)) continue;
    for (const key of Object.keys(row)) {
      const prev = counts.get(key);
      if (prev === undefined) {
        order.push(key);
        counts.set(key, 1);
      } else {
        counts.set(key, prev + 1);
      }
    }
  }

  // Prefer keys present across more rows while preserving natural first-seen order on ties.
  const ranked = [...order].sort((a, b) => {
    const diff = (counts.get(b) || 0) - (counts.get(a) || 0);
    return diff !== 0 ? diff : order.indexOf(a) - order.indexOf(b);
  });
  return {
    columns: ranked.slice(0, MAX_PREVIEW_COLUMNS),
    totalColumns: order.length,
  };
}

export function inspectStructuredValue(value: unknown): StructuredPreview {
  if (typeof value === "string") {
    const parsed = tryParseStructuredJson(value);
    if (parsed !== undefined) {
      const inner = inspectStructuredValue(parsed);
      if (inner.kind !== "scalar") return inner;
    }
    const lineCount = value.split("\n").length;
    if (value.length > LONG_TEXT_THRESHOLD || lineCount > LONG_TEXT_LINES) {
      return {
        kind: "long_text",
        length: value.length,
        excerpt: value.slice(0, LONG_TEXT_THRESHOLD) + (value.length > LONG_TEXT_THRESHOLD ? "…" : ""),
        raw: value,
      };
    }
    return { kind: "scalar", text: value };
  }

  if (Array.isArray(value)) {
    if (!value.length) return { kind: "scalar", text: "[]" };
    const sampleSize = Math.min(value.length, 50);
    let objectCount = 0;
    for (let i = 0; i < sampleSize; i++) {
      if (isPlainObject(value[i])) objectCount++;
    }
    if (objectCount > 0 && objectCount * 2 >= sampleSize) {
      const { columns, totalColumns } = extractColumns(value);
      if (columns.length > 0) {
        return {
          kind: "records",
          total: value.length,
          columns,
          totalColumns,
          rows: value as Record<string, unknown>[],
          raw: value,
        };
      }
    }
    return {
      kind: "list",
      total: value.length,
      items: value,
      raw: value,
    };
  }

  if (isPlainObject(value)) {
    const entries = Object.entries(value);
    if (!entries.length) return { kind: "scalar", text: "{}" };
    return {
      kind: "object",
      totalKeys: entries.length,
      entries,
      raw: value,
    };
  }

  return { kind: "scalar", text: String(value) };
}

export function formatCellValue(value: unknown, maxLen = 120): string {
  if (value === null || value === undefined) return "";
  let text: string;
  if (typeof value === "string") {
    text = value.replace(/\r?\n/g, " ");
  } else if (typeof value === "number" || typeof value === "boolean") {
    text = String(value);
  } else if (Array.isArray(value)) {
    if (
      value.length <= 4 &&
      value.every((item) => item === null || typeof item !== "object")
    ) {
      text = value.map((item) => (item == null ? "" : String(item))).join(", ");
    } else {
      text = `[${value.length}]`;
    }
  } else if (isPlainObject(value)) {
    const keys = Object.keys(value);
    if (keys.length <= 3) {
      try {
        text = JSON.stringify(value);
      } catch {
        text = `{${keys.length}}`;
      }
    } else {
      text = `{${keys.length}}`;
    }
  } else {
    text = String(value);
  }
  return text.length > maxLen ? text.slice(0, maxLen) + "…" : text;
}

function recordMatches(row: unknown, needle: string): boolean {
  if (!isPlainObject(row)) return formatCellValue(row, 400).toLowerCase().includes(needle);
  for (const val of Object.values(row)) {
    if (val === null || val === undefined) continue;
    if (typeof val === "string") {
      if (val.toLowerCase().includes(needle)) return true;
    } else if (typeof val === "number" || typeof val === "boolean") {
      if (String(val).toLowerCase().includes(needle)) return true;
    } else {
      try {
        if (JSON.stringify(val).toLowerCase().includes(needle)) return true;
      } catch {
        // ignore unserializable nested values
      }
    }
  }
  return false;
}

export interface RecordPageItem {
  index: number;
  cells: string[];
  raw: unknown;
  extraFieldCount: number;
}

export interface RecordPageResult {
  total: number;
  filteredTotal: number;
  page: number;
  totalPages: number;
  start: number;
  end: number;
  items: RecordPageItem[];
}

function buildRecordPageItem(
  row: unknown,
  index: number,
  columns: string[],
  colSet: Set<string>,
): RecordPageItem {
  if (!isPlainObject(row)) {
    return {
      index,
      cells: columns.map((_, ci) => (ci === 0 ? formatCellValue(row) : "")),
      raw: row,
      extraFieldCount: 0,
    };
  }
  let extraFieldCount = 0;
  for (const key of Object.keys(row)) {
    if (!colSet.has(key)) extraFieldCount++;
  }
  return {
    index,
    cells: columns.map((col) => formatCellValue(row[col])),
    raw: row,
    extraFieldCount,
  };
}

export function formatSingleRowJson(row: unknown): string {
  try {
    return JSON.stringify(row, null, 2);
  } catch {
    return String(row);
  }
}

export function sliceRecords(
  data: RecordsPreview,
  options: { query?: string; page?: number; pageSize?: number } = {},
): RecordPageResult {
  const pageSize = Math.max(1, options.pageSize || DEFAULT_PAGE_SIZE);
  const needle = (options.query || "").trim().toLowerCase();
  const colSet = new Set(data.columns);
  const matchedIndices: number[] = [];
  if (!needle) {
    const total = data.rows.length;
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    const page = Math.min(Math.max(0, options.page || 0), totalPages - 1);
    const startIdx = page * pageSize;
    const endIdx = Math.min(total, startIdx + pageSize);
    const items: RecordPageItem[] = [];
    for (let i = startIdx; i < endIdx; i++) {
      items.push(buildRecordPageItem(data.rows[i], i + 1, data.columns, colSet));
    }
    return {
      total,
      filteredTotal: total,
      page,
      totalPages,
      start: total ? startIdx + 1 : 0,
      end: endIdx,
      items,
    };
  }

  for (let i = 0; i < data.rows.length; i++) {
    if (recordMatches(data.rows[i], needle)) matchedIndices.push(i);
  }
  const filteredTotal = matchedIndices.length;
  const totalPages = Math.max(1, Math.ceil(filteredTotal / pageSize));
  const page = Math.min(Math.max(0, options.page || 0), totalPages - 1);
  const startIdx = page * pageSize;
  const endIdx = Math.min(filteredTotal, startIdx + pageSize);
  const items: RecordPageItem[] = [];
  for (let pos = startIdx; pos < endIdx; pos++) {
    const i = matchedIndices[pos];
    items.push(buildRecordPageItem(data.rows[i], i + 1, data.columns, colSet));
  }
  return {
    total: data.rows.length,
    filteredTotal,
    page,
    totalPages,
    start: filteredTotal ? startIdx + 1 : 0,
    end: endIdx,
    items,
  };
}

export interface ListPageResult {
  total: number;
  filteredTotal: number;
  page: number;
  totalPages: number;
  start: number;
  end: number;
  items: { index: number; text: string }[];
}

export function sliceList(
  data: ListPreview,
  options: { query?: string; page?: number; pageSize?: number } = {},
): ListPageResult {
  const pageSize = Math.max(1, options.pageSize || DEFAULT_PAGE_SIZE);
  const needle = (options.query || "").trim().toLowerCase();
  const matched: { index: number; text: string }[] = [];
  for (let i = 0; i < data.items.length; i++) {
    const text = formatCellValue(data.items[i], 240);
    if (!needle || text.toLowerCase().includes(needle)) {
      matched.push({ index: i + 1, text });
    }
  }
  const filteredTotal = matched.length;
  const totalPages = Math.max(1, Math.ceil(filteredTotal / pageSize));
  const page = Math.min(Math.max(0, options.page || 0), totalPages - 1);
  const startIdx = page * pageSize;
  const endIdx = Math.min(filteredTotal, startIdx + pageSize);
  return {
    total: data.items.length,
    filteredTotal,
    page,
    totalPages,
    start: filteredTotal ? startIdx + 1 : 0,
    end: endIdx,
    items: matched.slice(startIdx, endIdx),
  };
}

export interface ObjectPageEntry {
  key: string;
  summary: string;
  raw: unknown;
  isNestedCollection: boolean;
}

export interface ObjectPageResult {
  total: number;
  filteredTotal: number;
  page: number;
  totalPages: number;
  start: number;
  end: number;
  items: ObjectPageEntry[];
}

export function sliceObject(
  data: ObjectPreview,
  options: { query?: string; page?: number; pageSize?: number } = {},
): ObjectPageResult {
  const pageSize = Math.max(1, options.pageSize || DEFAULT_PAGE_SIZE);
  const needle = (options.query || "").trim().toLowerCase();
  const matched: ObjectPageEntry[] = [];
  for (const [key, val] of data.entries) {
    const inspected = inspectStructuredValue(val);
    const isNestedCollection = inspected.kind === "records" || inspected.kind === "list";
    const summary = isNestedCollection
      ? inspected.kind === "records"
        ? `[${inspected.total}]`
        : `[${inspected.total}]`
      : formatCellValue(val, 240);
    if (
      !needle ||
      key.toLowerCase().includes(needle) ||
      summary.toLowerCase().includes(needle)
    ) {
      matched.push({ key, summary, raw: val, isNestedCollection });
    }
  }
  const filteredTotal = matched.length;
  const totalPages = Math.max(1, Math.ceil(filteredTotal / pageSize));
  const page = Math.min(Math.max(0, options.page || 0), totalPages - 1);
  const startIdx = page * pageSize;
  const endIdx = Math.min(filteredTotal, startIdx + pageSize);
  return {
    total: data.entries.length,
    filteredTotal,
    page,
    totalPages,
    start: filteredTotal ? startIdx + 1 : 0,
    end: endIdx,
    items: matched.slice(startIdx, endIdx),
  };
}

export interface RawExcerpt {
  text: string;
  truncated: boolean;
  shownChars: number;
}

export function formatRawExcerpt(
  value: unknown,
  maxChars = MAX_RAW_CHARS,
): RawExcerpt {
  if (typeof value === "string") {
    if (value.length <= maxChars) {
      return { text: value, truncated: false, shownChars: value.length };
    }
    return {
      text: value.slice(0, maxChars) + "\n…",
      truncated: true,
      shownChars: maxChars,
    };
  }
  // Avoid allocating huge multi-megabyte strings for large arrays when only an excerpt is needed.
  if (Array.isArray(value) && value.length > 200) {
    const chunks: string[] = ["["];
    let size = 1;
    let truncated = false;
    for (let i = 0; i < value.length; i++) {
      let piece: string;
      try {
        piece = JSON.stringify(value[i], null, 2);
      } catch {
        piece = String(value[i]);
      }
      const indented = piece
        .split("\n")
        .map((line) => "  " + line)
        .join("\n");
      const sep = i === 0 ? "\n" : ",\n";
      if (size + sep.length + indented.length > maxChars) {
        chunks.push(
          `\n  /* … (${value.length - i} more items omitted) */\n]`,
        );
        truncated = true;
        break;
      }
      chunks.push(sep, indented);
      size += sep.length + indented.length;
    }
    if (!truncated) chunks.push("\n]");
    const text = chunks.join("");
    return { text, truncated, shownChars: Math.min(size, maxChars) };
  }
  let full: string;
  try {
    full = JSON.stringify(value, null, 2);
  } catch {
    full = String(value);
  }
  if (full.length <= maxChars) {
    return { text: full, truncated: false, shownChars: full.length };
  }
  return {
    text: full.slice(0, maxChars) + "\n…",
    truncated: true,
    shownChars: maxChars,
  };
}
