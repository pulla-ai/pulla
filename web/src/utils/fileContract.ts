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

// Keep these checks aligned with work/file_contract.py. The server validates again.
export function missingFiles(expected: string[] = [], files: { name: string; original_filename?: string; generated_summary?: boolean }[]) {
  const names = files.map(file => (file.original_filename || file.name).split("/").pop()!.toLowerCase());
  const hasRealFile = files.some(file => !!file.name?.trim() && !file.generated_summary);
  const missing = (pattern: string) => {
    const p = pattern.trim().toLowerCase();
    if (p === ANY_FILE) return !hasRealFile;
    if (p.includes("{")) {
      const parts = p.split(/\{[^{}\/]+\}/).map(part => part.replace(/[.*+?^$()|[\]\\{}]/g, "\\$&"));
      const legacy = new RegExp("^" + parts.join("[^/]+") + "$");
      return !names.some(name => legacy.test(name));
    }
    if (p.startsWith(".") || p.startsWith("*.")) {
      return !names.some(name => name.endsWith(p.startsWith("*") ? p.slice(1) : p));
    }
    if (p.includes(".") && !p.endsWith(".")) return !names.includes(p);
    return !names.some(name => name === p || name.replace(/\.[^.]+$/, "") === p);
  };
  return expected.filter(pattern => pattern.split("|").every(missing));
}

export function describeFiles(patterns: string[], or: string, separator: string, anyFileLabel = ANY_FILE) {
  return patterns
    .map(p => (isAnyFile(p) ? anyFileLabel : p.split("|").map(s => s.trim()).join(or)))
    .join(separator);
}
