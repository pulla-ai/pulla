import type { InjectionKey, Ref } from 'vue';
import type { ChatSessionDetail } from '../api';

// Session-local search intent also works when the result is the already open chat.
export const chatSearchKey: InjectionKey<Ref<{ id: string; q: string } | null>> = Symbol('pulla-chat-search');

type SessionTitle = Pick<ChatSessionDetail, 'id' | 'title' | 'updated_at' | 'title_locked'>;
export const chatRenameKey: InjectionKey<{
  claim(key: string): boolean;
  release(key: string): void;
  sidebarTitle: Ref<SessionTitle | null>;
}> = Symbol('pulla-rename');

export const vSelectTitle = {
  mounted(input: HTMLInputElement) { input.focus(); input.select(); },
};

// A rename response can contain an older snapshot of the entire conversation.
export function withSessionTitle<T extends SessionTitle>(current: T, saved: SessionTitle): T {
  if (current.id !== saved.id) return current;
  return { ...current, title: saved.title, title_locked: saved.title_locked, updated_at: saved.updated_at };
}

export type Supplement = { input_id: string; text: string; state: string; source?: string };

// The SDK state can arrive before either the HTTP response or the text event.
export function updateSupplement(items: Supplement[], update: Supplement) {
  const item = items.find(s => s.input_id === update.input_id);
  if (!item) {
    items.push(update);
    return;
  }
  if (update.text) item.text = update.text;
  if (update.source) item.source = update.source;
  if (item.state === 'queued') item.state = update.state;
}

// The final message can be visible while the server is still closing this turn.
export function hasSavedReply(messages: ChatSessionDetail["messages"], turnId: string) {
  return !!turnId && messages.some(m => m.role === "assistant" && m.body.turn_id === turnId);
}

// Reuse explicitly opened history when SSE or a workbench refresh brings a new tail.
// Seq numbers can be reused after a rewind; only join overlapping, identical turns.
export function mergeHistory(previous: ChatSessionDetail | null, next: ChatSessionDetail): ChatSessionDetail {
  const anchor = next.messages[0];
  if (!next.has_older_messages || !anchor || previous?.id !== next.id) return next;
  const at = previous.messages.findIndex(item => item.seq === anchor.seq && item.created_at === anchor.created_at);
  if (at <= 0) return next;
  return {
    ...next,
    messages: [...previous.messages.slice(0, at), ...next.messages],
    has_older_messages: !!previous.has_older_messages,
  };
}
