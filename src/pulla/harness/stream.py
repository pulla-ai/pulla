"""Stream text by SDK block boundaries. Characters never identify an event type."""


def update_text(emit, state, parts, *, delta=None, index=0, complete=None):
    pending = state.setdefault("pending_text", {})
    if delta is not None:
        pending[index] = pending.get(index, "") + delta
    elif complete is not None:
        # The SDK emits a complete text block after its streamed deltas.
        if pending:
            pending.pop(next(iter(pending)))
        parts.append(complete)
    previous = state.get("visible", "")
    visible = "\n\n".join([*parts, *pending.values()])
    if visible != previous:
        if visible.startswith(previous):
            emit("text_delta", text=visible[len(previous):])
        else:
            emit("text", text=visible)
    state["visible"] = state["partial"] = visible
