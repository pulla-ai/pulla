/** Merge a streamed chunk into the visible prefix without overlapping. */

function commonPrefixLen(left: string, right: string): number {
  const limit = Math.min(left.length, right.length);
  let index = 0;
  while (index < limit && left[index] === right[index]) index += 1;
  return index;
}

function commonSuffixLen(left: string, right: string): number {
  const limit = Math.min(left.length, right.length);
  let index = 0;
  while (index < limit && left[left.length - 1 - index] === right[right.length - 1 - index]) {
    index += 1;
  }
  return index;
}

function editDistanceAtMost(left: string, right: string, cap: number): number {
  if (Math.abs(left.length - right.length) > cap) return cap + 1;
  let previous: number[] = Array.from({ length: right.length + 1 }, (_, i) => i);
  for (let i = 1; i <= left.length; i += 1) {
    const current: number[] = [i, ...Array(right.length).fill(cap + 1)];
    const start = Math.max(1, i - cap);
    const end = Math.min(right.length, i + cap);
    for (let j = start; j <= end; j += 1) {
      const cost = left[i - 1] === right[j - 1] ? 0 : 1;
      current[j] = Math.min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost);
    }
    previous = current;
    if (Math.min(...previous) > cap) return cap + 1;
  }
  return previous[right.length];
}

export function isNearRevision(current: string, chunk: string): boolean {
  if (!current || !chunk) return false;
  const prefix = commonPrefixLen(current, chunk);
  const left = current.slice(prefix);
  const right = chunk.slice(prefix);
  const suffix = commonSuffixLen(left, right);
  const midLeft = suffix ? left.slice(0, left.length - suffix) : left;
  const midRight = suffix ? right.slice(0, right.length - suffix) : right;
  const shared = prefix + suffix;
  const mid = Math.max(midLeft.length, midRight.length);
  const longer = Math.max(current.length, chunk.length);
  if (shared >= 4 && mid <= 4 && mid < shared && shared >= 0.55 * longer) return true;
  const shorter = Math.min(current.length, chunk.length);
  if (shorter >= 8 && Math.abs(current.length - chunk.length) <= 3) {
    const distance = editDistanceAtMost(current, chunk, 3);
    if (distance <= 3 && distance <= Math.max(1, Math.floor(longer / 8))) return true;
  }
  return false;
}

export function mergeTextDelta(current: string, chunk: string): string {
  if (!chunk) return current;
  if (!current) return chunk;
  if (chunk === current) return current;
  if (chunk.startsWith(current)) return chunk;
  if (current.startsWith(chunk)) return current;
  if (isNearRevision(current, chunk)) return chunk.length >= current.length ? chunk : current;
  const limit = Math.min(current.length, chunk.length);
  for (let size = limit; size > 0; size--) {
    if (current.endsWith(chunk.slice(0, size))) return current + chunk.slice(size);
  }
  return current + chunk;
}
