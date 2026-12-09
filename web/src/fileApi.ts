import { getToken, request } from './api';
import { t } from './i18n';

export type FileEntry = {
  path: string; name: string; kind: 'dir' | 'file'; size: number; modified: number;
  etag: string; mime: string; readonly: boolean; managed?: boolean; symlink?: boolean; target?: string;
};
export type FileContext = {
  mode: 'local' | 'docker'; root: string; home: string; session_path: string | null; session_title: string | null; max_upload: number;
  shortcuts: { name: string; path: string }[];
  sessions: { id: string; title: string; path: string; updated_at: string; builder_id?: string }[];
};
export type FileListing = { path: string; parent: string; files: FileEntry[]; total: number; next_offset: number | null; truncated: boolean; readonly: boolean };
export type Preview = Omit<FileEntry, 'kind'> & { kind: string; text?: string; binary?: boolean; rows?: string[][]; sheets?: string[]; sheet?: string; truncated?: boolean; next_offset?: number | null; editable?: boolean };
export type Grant = { key: string; path: string; mode: string };
export type TrashEntry = { id: string; name: string; path: string; deleted_at: number };

function query(values: Record<string, string | number | boolean | undefined>) {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) if (value !== undefined) q.set(key, typeof value === 'boolean' ? (value ? '1' : '0') : String(value));
  return q.toString();
}
export const fileApi = {
  context: (sessionId?: string) => request<FileContext>('/api/filesystem/context?' + query({ session_id: sessionId })),
  list: (path: string, options: Record<string, string | number | boolean> = {}) => request<FileListing>('/api/filesystem/list?' + query({ path, ...options })),
  preview: (path: string, options: Record<string, string | number> = {}) => request<Preview>('/api/filesystem/preview?' + query({ path, ...options })),
  operate: <T = FileEntry>(op: string, args: Record<string, unknown>) => request<T>('/api/filesystem/operation', { method: 'POST', body: JSON.stringify({ op, ...args }) }),
  trash: () => request<{ items: TrashEntry[] }>('/api/filesystem/trash'),
  grants: (sid: string) => request<{ grants: Grant[] }>(`/api/filesystem/permissions/${encodeURIComponent(sid)}`),
  revoke: (sid: string, key: string) => request(`/api/filesystem/permissions/${encodeURIComponent(sid)}`, { method: 'DELETE', body: JSON.stringify({ key }) }),
  reference: (sid: string, path: string) => request(`/api/filesystem/permissions/${encodeURIComponent(sid)}`, { method: 'POST', body: JSON.stringify({ path }) }),
  url: (paths: string[], inline = false) => {
    const q = new URLSearchParams(); paths.forEach(path => q.append('path', path));
    if (inline) q.set('inline', '1');
    return '/api/filesystem/download?' + q.toString();
  },
  download: (paths: string[]) => {
    const a = document.createElement('a'); a.href = fileApi.url(paths); a.download = ''; document.body.append(a); a.click(); a.remove();
  },
  upload: (file: File, path: string, conflict: string, progress: (percent: number) => void, signal?: AbortSignal) => new Promise<FileEntry>((resolve, reject) => {
    const identity = getToken(), xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/filesystem/upload');
    if (identity) xhr.setRequestHeader('Authorization', 'Bearer ' + identity);
    xhr.withCredentials = true;
    xhr.upload.onprogress = e => { if (e.lengthComputable) progress(Math.round(e.loaded / e.total * 100)); };
    const abort = () => xhr.abort(); signal?.addEventListener('abort', abort, { once: true });
    xhr.onloadend = () => signal?.removeEventListener('abort', abort);
    xhr.onerror = () => reject(Error(t('files.uploadErrNetwork')));
    xhr.onabort = () => reject(new DOMException(t('files.uploadAborted'), 'AbortError'));
    xhr.onload = () => {
      if (identity !== getToken()) return reject(Error(t('files.uploadAccountSwitched')));
      let data; try { data = JSON.parse(xhr.responseText); } catch { return reject(Error(t('files.uploadIncomplete'))); }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(Object.assign(Error(data.error || t('files.uploadFailed')), { status: xhr.status }));
    };
    if (signal?.aborted) return reject(new DOMException(t('files.uploadAborted'), 'AbortError'));
    const body = new FormData(); body.append('file', file); body.append('path', path); body.append('conflict', conflict); xhr.send(body);
  }),
};

export function sizeLabel(bytes: number) {
  if (bytes < 1024) return bytes + ' B';
  const units = ['KB', 'MB', 'GB', 'TB']; let n = bytes / 1024, i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${n >= 10 ? n.toFixed(0) : n.toFixed(1)} ${units[i]}`;
}
export function joinPath(base: string, name: string) { return base.replace(/\/$/, '') + '/' + name; }
export function parentPath(path: string) { return path.split('/').slice(0, -1).join('/') || '/'; }
