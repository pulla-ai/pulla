export function validFiles(values: string[] | undefined) {
  return !!values?.length && values.flatMap(group => group.split("|")).every((value) => {
    const v = value.trim();
    const core = v.startsWith('*.') ? v.slice(2) : v.startsWith('.') ? v.slice(1) : v;
    return !!core.replaceAll('.', '') && !/[\\/\*?\[\]]/.test(core) && !/[\\/]/.test(v);
  });
}

// Keep these checks aligned with work/file_contract.py. The server validates again.
export function missingFiles(expected: string[] = [], files: {name: string}[]) {
  const names = files.map(file => file.name.toLowerCase());
  const missing = (pattern: string) => {
    const p = pattern.trim().toLowerCase();
    if (p.startsWith(".") || p.startsWith("*.")) {
      return !names.some(name => name.endsWith(p.startsWith("*") ? p.slice(1) : p));
    }
    if (p.includes(".") && !p.endsWith(".")) return !names.includes(p);
    return !names.some(name => name === p || name.replace(/\.[^.]+$/, "") === p);
  }
  return expected.filter(pattern => pattern.split("|").every(missing));
}

export function describeFiles(patterns: string[], or: string, separator: string) {
  return patterns.map(p => p.split("|").map(s => s.trim()).join(or)).join(separator);
}
