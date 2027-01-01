import type { BrowserInput } from "../api";

// Keep DOM order even on a slow connection. Only adjacent, unsent events on
// the same tab can merge. Never retry an input with an uncertain outcome.
export function browserInputQueue(post: (input: BrowserInput) => Promise<unknown>, onError: (error: unknown) => void) {
  const pending: BrowserInput[] = [];
  let running: Promise<void> | undefined;

  async function drain() {
    try {
      while (pending.length) await post(pending.shift()!);
    } catch (error) {
      pending.length = 0;
      onError(error);
    } finally {
      running = undefined;
    }
  }

  function send(input: BrowserInput) {
    const tail = pending.at(-1);
    if (!tail || tail.tab !== input.tab || tail.kind !== input.kind) {
      pending.push(input);
    } else if (input.kind === "scroll") {
      tail.dx = (tail.dx || 0) + (input.dx || 0);
      tail.dy = (tail.dy || 0) + (input.dy || 0);
      tail.x = input.x;
      tail.y = input.y;
    } else if (input.kind === "move") {
      pending[pending.length - 1] = input;
    } else if (input.kind === "type") {
      tail.text = (tail.text || "") + input.text;
    } else {
      pending.push(input);
    }
    running ??= drain();
  }

  return { send, flush: () => running, clear: () => { pending.length = 0; } };
}

export function wheelDelta(event: WheelEvent, pageHeight: number) {
  const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? pageHeight : 1;
  return { dx: event.deltaX * unit, dy: event.deltaY * unit };
}
