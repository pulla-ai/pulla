import type { InjectionKey } from "vue";
import type { ChatSessionDetail } from "../api";

export type ComposerDraft = { text: string; files: File[]; uploaded: string[] };
// Provided by the authenticated shell. Files stay in memory, never in browser storage.
export const composerDraftsKey: InjectionKey<Map<string, ComposerDraft>> = Symbol("pulla-composer");

export function draftKey(actor: string, session: string, detail: ChatSessionDetail | null, launch?: string) {
  if (!session) return JSON.stringify([actor, "new", launch || ""]);
  // Do not briefly restore the previous order's inputs while the new session is loading.
  if (detail?.id !== session) return "";
  const card = detail.work_card;
  if (card?.type === "opening") return JSON.stringify([actor, session, "opening", card.draft_id || card.id || card.kind]);
  return JSON.stringify([actor, session, "chat", detail.work_kind, detail.work_id]);
}
