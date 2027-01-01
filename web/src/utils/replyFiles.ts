import type { WorkspaceFile } from "../api";

// Only session-relative names are eligible. A qualified name must match the entire path.
export function replyFiles(text: string, files: WorkspaceFile[], sessionId: string): WorkspaceFile[] {
  const source = text.replaceAll("\\", "/").replaceAll("/pulla/sessions/" + sessionId + "/", "");
  const mentions: { start: number; end: number; path: string }[] = [];
  for (const file of files) {
    const path = file.path;
    if (file.kind !== "file" || file.shared || !path || !source.includes(path) ||
        path.split("/").some(p => !p || p.startsWith(".") || ["shared", "uploads", "imports"].includes(p))) continue;
    let pos = source.indexOf(path);
    while (pos >= 0) {
      const start = source.slice(0, pos).replace(/(^|\s)\.\/$/, "$1");
      const end = source.slice(pos + path.length);
      if (!/[\p{L}\p{N}_./-]$/u.test(start) && !/^(?:[\p{L}\p{N}_/-]|\.\w)/u.test(end)) {
        mentions.push({ start: pos, end: pos + path.length, path });
      }
      pos = source.indexOf(path, pos + path.length);
    }
  }
  // "June sales.csv" may sit beside "sales.csv". Each mention links to one file.
  const paths = new Set<string>();
  let through = 0;
  for (const hit of mentions.sort((a, b) => a.start - b.start || b.end - a.end)) {
    if (hit.start < through) continue;
    paths.add(hit.path);
    through = hit.end;
  }
  return files.filter(f => paths.has(f.path));
}
