export interface HighlightSegment {
  text: string;
  hit: boolean;
}

export interface PreparedSheetTable {
  headers: string[] | null;
  bodyRows: string[][];
  bodyRowNumbers: number[];
}

export function splitHighlight(value: string, query?: string): HighlightSegment[] {
  const text = String(value ?? "");
  const needle = (query || "").trim();
  if (!needle || !text) return [{ text, hit: false }];
  const lower = text.toLowerCase();
  const target = needle.toLowerCase();
  const segments: HighlightSegment[] = [];
  let pos = 0;
  while (pos < text.length) {
    const idx = lower.indexOf(target, pos);
    if (idx < 0) {
      segments.push({ text: text.slice(pos), hit: false });
      break;
    }
    if (idx > pos) segments.push({ text: text.slice(pos, idx), hit: false });
    segments.push({ text: text.slice(idx, idx + needle.length), hit: true });
    pos = idx + needle.length;
  }
  return segments.length ? segments : [{ text, hit: false }];
}

export function prepareSheetTable(
  rows?: string[][] | null,
  rowNumbers?: number[] | null,
  headerRow?: string[] | null,
): PreparedSheetTable {
  const list = Array.isArray(rows) ? rows : [];
  const nums = list.map((_, idx) => rowNumbers?.[idx] ?? idx + 1);
  if (!list.length) {
    return {
      headers: headerRow && headerRow.length ? headerRow : null,
      bodyRows: [],
      bodyRowNumbers: [],
    };
  }
  const firstIsRowOne = nums[0] === 1;
  if (firstIsRowOne && list.length > 1) {
    return {
      headers: list[0],
      bodyRows: list.slice(1),
      bodyRowNumbers: nums.slice(1),
    };
  }
  if (headerRow && headerRow.length) {
    if (firstIsRowOne) {
      return {
        headers: list[0],
        bodyRows: [],
        bodyRowNumbers: [],
      };
    }
    return {
      headers: headerRow,
      bodyRows: list,
      bodyRowNumbers: nums,
    };
  }
  return {
    headers: null,
    bodyRows: list,
    bodyRowNumbers: nums,
  };
}
