export const ANY_FILE = "any_file";

export function isAnyFile(value: string | undefined): boolean {
  return typeof value === "string" && value.trim().toLowerCase() === ANY_FILE;
}

export function validFiles(values: string[] | undefined) {
  return !!values?.length && values.every((group) => {
    const parts = group.split("|").map(v => v.trim());
    if (parts.some(p => p.toLowerCase() === ANY_FILE)) {
      return parts.length === 1;
    }
    return parts.every((v) => {
      if (!v || v === "*" || v === "*.*" || v === ".*" || v === "." || v === "..") return false;
      const core = v.startsWith("*.") ? v.slice(2) : v.startsWith(".") ? v.slice(1) : v;
      return !!core.replaceAll(".", "") && !/[\\/\*?\[\]]/.test(core) && !/[\\/{}<>]/.test(v);
    });
  });
}

function partMatchesFile(
  part: string,
  fileName: string,
  isReal: boolean,
): boolean {
  const p = part.trim().toLowerCase();
  if (p === ANY_FILE) return isReal;
  if (!fileName) return false;
  if (p.includes("{")) {
    const parts = p.split(/\{[^{}\/]+\}/).map(seg => seg.replace(/[.*+?^$()|[\]\\{}]/g, "\\$&"));
    const legacy = new RegExp("^" + parts.join("[^/]+") + "$");
    return legacy.test(fileName);
  }
  if (p.startsWith(".") || p.startsWith("*.")) {
    return fileName.endsWith(p.startsWith("*") ? p.slice(1) : p);
  }
  if (p.includes(".") && !p.endsWith(".")) return fileName === p;
  return fileName === p || fileName.replace(/\.[^.]+$/, "") === p;
}

function partSpecificity(part: string): number {
  const p = part.trim().toLowerCase();
  if (p === ANY_FILE) return 4;
  if (p.startsWith(".") || p.startsWith("*.")) return 3;
  if (p.includes("{")) return 2;
  if (p.includes(".") && !p.endsWith(".")) return 0;
  return 1;
}

function clauseSpecificity(clause: string): number {
  return Math.min(...clause.split("|").map(partSpecificity));
}

// Keep these checks aligned with work/file_contract.py. The server validates again.
export function missingFiles(expected: string[] = [], files: { name: string; original_filename?: string; generated_summary?: boolean }[]) {
  if (!expected.length) return [];
  const fileInfos = files.map(file => ({
    name: ((file.original_filename || file.name) || "").split("/").pop()!.toLowerCase(),
    isReal: !!file.name?.trim() && !file.generated_summary,
  }));
  const adj = expected.map(clause => {
    const parts = clause.split("|").map(s => s.trim());
    const matches: number[] = [];
    for (let fi = 0; fi < fileInfos.length; fi++) {
      if (parts.some(part => partMatchesFile(part, fileInfos[fi].name, fileInfos[fi].isReal))) {
        matches.push(fi);
      }
    }
    return matches;
  });
  const order = expected
    .map((clause, idx) => ({ idx, spec: clauseSpecificity(clause) }))
    .sort((a, b) => a.spec - b.spec || a.idx - b.idx)
    .map(item => item.idx);

  const matchedFile = new Map<number, number>();
  const matchedClause = new Set<number>();

  function augment(ci: number, seen: Set<number>): boolean {
    for (const fi of adj[ci]) {
      if (seen.has(fi)) continue;
      seen.add(fi);
      const prev = matchedFile.get(fi);
      if (prev === undefined || augment(prev, seen)) {
        matchedFile.set(fi, ci);
        return true;
      }
    }
    return false;
  }

  for (const ci of order) {
    if (augment(ci, new Set())) {
      matchedClause.add(ci);
    }
  }

  return expected.filter((_, idx) => !matchedClause.has(idx));
}

export function describeFiles(patterns: string[], or: string, separator: string, anyFileLabel = ANY_FILE) {
  return patterns
    .map(p => (isAnyFile(p) ? anyFileLabel : p.split("|").map(s => s.trim()).join(or)))
    .join(separator);
}
