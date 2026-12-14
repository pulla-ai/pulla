export function fileParts(pattern: string) {
  if (pattern.startsWith('*.')) return { name: '', suffix: pattern.slice(1) };
  if (pattern.startsWith('.')) return { name: '', suffix: pattern };
  const dot = pattern.lastIndexOf('.');
  return dot > 0 ? { name: pattern.slice(0, dot), suffix: pattern.slice(dot) } : { name: pattern, suffix: '' };
}
export function validFiles(values: string[] | undefined) {
  return !!values?.length && values.every((value) => {
    const v = value.trim();
    const core = v.startsWith('*.') ? v.slice(2) : v.startsWith('.') ? v.slice(1) : v;
    return !!core.replaceAll('.', '') && !/[\\/\*?\[\]]/.test(core) && !/[\\/]/.test(v);
  });
}

// Keep these checks aligned with work/file_contract.py. The server validates again.
export function missingFiles(expected: string[] = [], files: {name: string}[]) {
  const names = files.map(file => file.name.toLowerCase());
  return expected.filter(pattern => {
    const p = pattern.trim().toLowerCase();
    if (p.startsWith(".") || p.startsWith("*.")) {
      return !names.some(name => name.endsWith(p.startsWith("*") ? p.slice(1) : p));
    }
    if (p.includes(".") && !p.endsWith(".")) return !names.includes(p);
    return !names.some(name => name === p || name.replace(/\.[^.]+$/, "") === p);
  });
}
