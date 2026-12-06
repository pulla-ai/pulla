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
