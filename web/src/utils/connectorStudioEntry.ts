export interface StudioSessionItem {
  id: string;
  title: string;
  connector_id?: string | null;
  has_user_messages?: boolean;
}

export type StudioEntryAction =
  | { kind: "open"; sessionId: string }
  | { kind: "create"; connector: string };

export function resolveStudioEntry(
  sessions: StudioSessionItem[],
  query: { new?: unknown; connector?: unknown },
): StudioEntryAction {
  const isNew = query.new === "1" || query.new === 1 || query.new === true;
  const target = String(query.connector || "").trim();

  if (isNew) {
    const latestUnbound = sessions.find((s) => !s.connector_id);
    if (latestUnbound && latestUnbound.has_user_messages === false) {
      return { kind: "open", sessionId: latestUnbound.id };
    }
    return { kind: "create", connector: "" };
  }

  if (target) {
    const matched = sessions.find((s) => s.connector_id === target);
    if (matched) return { kind: "open", sessionId: matched.id };
    return { kind: "create", connector: target };
  }

  if (sessions.length) {
    return { kind: "open", sessionId: sessions[0].id };
  }
  return { kind: "create", connector: "" };
}
