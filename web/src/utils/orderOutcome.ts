import type { OrderOutcome, OutcomeFlag } from "../types/work";

export function delivered(outcome?: OrderOutcome): boolean {
  return !!outcome && outcome.original_count > 0 && !outcome.flags.length && !outcome.child_flags.length;
}

export function outcomeNotes(
  outcome: OrderOutcome | undefined,
  label: (flag: OutcomeFlag) => string,
  child: (text: string) => string,
) {
  if (!outcome) return [];
  const notes = outcome.flags.map(label);
  if (outcome.child_flags.length) notes.push(child(outcome.child_flags.map(label).join(" · ")));
  return notes;
}
