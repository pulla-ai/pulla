import { mergeTextDelta } from "../stream";
import type { ToolStep } from "../api";

export const LIVE_TOOLS_COLLAPSE_THRESHOLD = 12;
export const LIVE_TOOLS_TAIL_SIZE = 10;

export interface LiveToolItem extends ToolStep {
  stepNumber: number;
  title: string;
  argsSummary: string;
}

export interface LiveToolWindow {
  visible: LiveToolItem[];
  hiddenCount: number;
  hiddenFailedCount: number;
}

export function windowLiveTools(
  items: LiveToolItem[],
  expanded: boolean,
  threshold = LIVE_TOOLS_COLLAPSE_THRESHOLD,
  tailSize = LIVE_TOOLS_TAIL_SIZE,
): LiveToolWindow {
  if (expanded || items.length <= threshold) {
    return { visible: items, hiddenCount: 0, hiddenFailedCount: 0 };
  }
  const hiddenCount = Math.max(0, items.length - tailSize);
  let hiddenFailedCount = 0;
  for (let i = 0; i < hiddenCount; i++) {
    if (items[i]?.ok === false) hiddenFailedCount++;
  }
  return {
    visible: items.slice(hiddenCount),
    hiddenCount,
    hiddenFailedCount,
  };
}

export class StreamTextBuffer {
  private value = "";
  private dirty = false;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private readonly intervalMs: number;
  private readonly onFlush: (text: string) => void;

  constructor(onFlush: (text: string) => void, intervalMs = 120) {
    this.onFlush = onFlush;
    this.intervalMs = intervalMs;
  }

  appendDelta(delta: string): void {
    const next = mergeTextDelta(this.value, delta);
    if (next === this.value) return;
    this.value = next;
    this.dirty = true;
    this.schedule();
  }

  replace(text: string): void {
    if (text === this.value && !this.dirty) return;
    this.value = text;
    this.dirty = true;
    this.schedule();
  }

  current(): string {
    return this.value;
  }

  private schedule(): void {
    if (this.timer !== null) return;
    this.timer = setTimeout(() => {
      this.timer = null;
      if (this.dirty) {
        this.dirty = false;
        this.onFlush(this.value);
      }
    }, this.intervalMs);
  }

  flush(): string {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    if (this.dirty) {
      this.dirty = false;
      this.onFlush(this.value);
    }
    return this.value;
  }

  reset(): void {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    this.value = "";
    this.dirty = false;
  }
}

export interface ThrottledRefreshController {
  trigger: (opts?: { immediate?: boolean; minIntervalMs?: number }) => Promise<void>;
  cancel: () => void;
}

export function createThrottledRefresh(
  task: () => Promise<void>,
  defaultMinIntervalMs = 1500,
): ThrottledRefreshController {
  let inFlight: Promise<void> | null = null;
  let trailing = false;
  let lastStartedAt = 0;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let disposed = false;

  const runNow = async (): Promise<void> => {
    if (disposed) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (inFlight) {
      trailing = true;
      return inFlight;
    }
    lastStartedAt = Date.now();
    trailing = false;
    const p = Promise.resolve()
      .then(task)
      .catch(() => {})
      .finally(() => {
        if (inFlight === p) inFlight = null;
        if (!disposed && trailing) {
          trailing = false;
          void trigger({ minIntervalMs: defaultMinIntervalMs });
        }
      });
    inFlight = p;
    return p;
  };

  const trigger = (opts?: { immediate?: boolean; minIntervalMs?: number }): Promise<void> => {
    disposed = false;
    const minInterval = opts?.minIntervalMs ?? defaultMinIntervalMs;
    if (opts?.immediate) return runNow();
    if (inFlight) {
      trailing = true;
      return inFlight;
    }
    const elapsed = Date.now() - lastStartedAt;
    if (elapsed >= minInterval) return runNow();
    if (timer === null) {
      timer = setTimeout(() => {
        timer = null;
        void runNow();
      }, Math.max(0, minInterval - elapsed));
    }
    return Promise.resolve();
  };

  const cancel = () => {
    disposed = true;
    trailing = false;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  };

  return { trigger, cancel };
}
