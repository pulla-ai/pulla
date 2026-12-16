import type { InjectionKey, Ref } from 'vue';
import type { ChatSessionDetail } from '../api';

// Session-local search intent also works when the result is the already open chat.
export const chatSearchKey: InjectionKey<Ref<{ id: string; q: string } | null>> = Symbol('pulla-chat-search');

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
