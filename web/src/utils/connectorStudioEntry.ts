export interface StudioSessionItem {
  id: string;
  title: string;
  connector_id?: string | null;
  updated_at: string;
  first_message?: string | null;
  has_user_messages?: boolean;
  has_uploads?: boolean;
}

export function studioHistory(sessions: StudioSessionItem[], connector: string) {
  return sessions.filter((s) => (s.connector_id || "") === connector);
}

export type StudioEntryAction =
  | { kind: "open"; sessionId: string }
  | { kind: "create"; connector: string };

export function resolveStudioEntry(
  sessions: StudioSessionItem[],
  query: { new?: unknown; connector?: unknown },
  lastViewed?: string,
): StudioEntryAction {
  const isNew = query.new === "1" || query.new === 1 || query.new === true;
  const target = String(query.connector || "").trim();

  if (isNew) {
    const latestUnbound = sessions.find((s) => !s.connector_id);
    if (latestUnbound?.has_user_messages === false && !latestUnbound.has_uploads) {
      return { kind: "open", sessionId: latestUnbound.id };
    }
    return { kind: "create", connector: "" };
  }

  if (target) {
    const history = studioHistory(sessions, target);
    const matched = history.find((s) => s.id === lastViewed) ?? history[0];
    if (matched) return { kind: "open", sessionId: matched.id };
    return { kind: "create", connector: target };
  }

  if (sessions.length) {
    return { kind: "open", sessionId: sessions[0].id };
  }
  return { kind: "create", connector: "" };
}
