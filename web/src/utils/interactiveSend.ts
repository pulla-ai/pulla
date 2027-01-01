export interface InteractiveCardLike {
  request_id: string;
  tool: string;
  kind?: string;
  questions?: unknown[];
  fields?: unknown[];
}

export function isInteractiveQuestionCard(card: InteractiveCardLike): boolean {
  return (
    (card.kind === "question" || card.tool === "AskUserQuestion") &&
    Array.isArray(card.questions) &&
    card.questions.length > 0
  );
}

export function isInteractiveFormCard(card: InteractiveCardLike): boolean {
  return (
    (card.kind === "form" || card.tool === "RequestUserInteraction") &&
    Array.isArray(card.fields) &&
    card.fields.length > 0
  );
}

export function findActiveInteractiveCard<T extends InteractiveCardLike>(cards: readonly T[]): T | null {
  return cards.find((card) => isInteractiveFormCard(card) || isInteractiveQuestionCard(card)) ?? null;
}

export type ComposerSendMode = "interactive_free_text" | "supplement" | "new_turn";

export function resolveComposerSendMode(params: {
  busy: boolean;
  activeInteractiveCard: InteractiveCardLike | null;
}): ComposerSendMode {
  if (params.activeInteractiveCard) return "interactive_free_text";
  if (params.busy) return "supplement";
  return "new_turn";
}

export async function dispatchInteractiveFreeText<T extends InteractiveCardLike>(params: {
  sessionId: string;
  card: T;
  message: string;
  deny?: boolean;
  resolvePermission: (
    sessionId: string,
    requestId: string,
    decision: "allow" | "allow_session" | "allow_always" | "deny",
    answers?: Record<string, unknown>,
    opts?: { free_text?: string; reason?: string },
  ) => Promise<unknown>;
  removeCard: (requestId: string) => void;
  appendLiveUserMessage: (entry: { id: string; text: string }) => void;
}): Promise<void> {
  await params.resolvePermission(params.sessionId, params.card.request_id, params.deny ? "deny" : "allow", undefined, {
    free_text: params.message,
  });
  params.removeCard(params.card.request_id);
  params.appendLiveUserMessage({ id: params.card.request_id, text: params.message });
}
