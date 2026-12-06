import { t } from "./i18n";

const paths = new WeakMap<File, string>();

export function relativeName(file: File) {
  return paths.get(file) || file.webkitRelativePath || file.name;
}

export async function droppedFiles(transfer: DataTransfer | null, options: { includeHidden?: boolean; maxFiles?: number } = {}): Promise<File[]> {
  if (!transfer) return [];
  const entries = Array.from(transfer.items, (item) => item.webkitGetAsEntry?.()).filter(
    (entry): entry is FileSystemEntry => Boolean(entry),
  );
  if (!entries.length) return Array.from(transfer.files);
  const files: File[] = [];
  async function visit(entry: FileSystemEntry) {
    if (!options.includeHidden && (entry.name.startsWith(".") || ["node_modules", "__pycache__", "__MACOSX"].includes(entry.name)))
      return;
    if (entry.isFile) {
      const maxFiles = options.maxFiles || 256;
      if (files.length >= maxFiles) throw Error(t("chat.dropMaxFiles", { max: maxFiles }));
      const file = await new Promise<File>((ok, fail) => (entry as FileSystemFileEntry).file(ok, fail));
      paths.set(file, entry.fullPath.replace(/^\//, ""));
      files.push(file);
      return;
    }
    const reader = (entry as FileSystemDirectoryEntry).createReader();
    while (true) {
      const batch = await new Promise<FileSystemEntry[]>((ok, fail) => reader.readEntries(ok, fail));
      if (!batch.length) break;
      for (const child of batch) await visit(child);
    }
  }
  for (const entry of entries) await visit(entry);
  return files;
}
