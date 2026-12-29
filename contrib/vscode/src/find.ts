// The search that the picker and the Search view share.
//
// Both send a query to the sides the extension chose: this tree, the
// server, or both. Both drop the reply of a query that a newer one
// replaced, and both finish a filter word through the same call. The
// module touches no editor, so each rule is tested alone.

import { isFilterWord } from "./completion";
import { type Result, resultsOf } from "./results";
import type { Completion, Found, Nothing } from "./server";
import { sentence, THE_SERVER, THIS_MACHINE } from "./side";

/** What a search asks of a server, as much as this module reads. */
export interface Searcher {
  search(query: string, path: string, limit: number): Promise<Found>;
  complete(query: string, path: string): Promise<Completion>;
}

/** The sides a search reads. A side that it does not read is missing. */
export interface Sides<S extends Searcher = Searcher> {
  local?: S;
  remote?: S;
}

/** What one side answered. */
export interface SideResults {
  onServer: boolean;
  results: Result[];
  /** The text of a partial answer. */
  note?: string;
  /** Why the side gave no result: the text of the server, or of the failure. */
  failed?: string;
  /** Why the side found nothing. An older server gives no reason. */
  nothing?: Nothing;
  /** Whether the query ends in a filter word half typed, as the server knows it. */
  typing?: boolean;
}

async function ask(
  from: Searcher,
  onServer: boolean,
  query: string,
  root: string,
  limit: number,
): Promise<SideResults> {
  try {
    const found = await from.search(query, root, limit);
    const { note, nothing, typing } = found;
    return { onServer, results: resultsOf(found), note, nothing, typing };
  } catch (error) {
    return { onServer, results: [], failed: error instanceof Error ? error.message : String(error) };
  }
}

/**
 * Ask each side of *sides*, and give this tree first, then the server.
 * Two indexes score on two scales, so the lists stay apart. A side that
 * fails gives its reason, and the other side still answers.
 */
export function searchSides(
  sides: Sides,
  query: string,
  root: string,
  limit: number,
): Promise<SideResults[]> {
  const asked: Array<Promise<SideResults>> = [];
  if (sides.local !== undefined) {
    asked.push(ask(sides.local, false, query, root, limit));
  }
  if (sides.remote !== undefined) {
    asked.push(ask(sides.remote, true, query, root, limit));
  }
  return Promise.all(asked);
}

/**
 * Whether a list that follows the typing keeps what it shows: the query
 * ends in a filter word half typed, so this answer is for no whole word.
 * A failure, and a result of a side that knows no such word, still show.
 */
export function halfTyped(sides: readonly SideResults[]): boolean {
  return (
    sides.some((side) => side.typing) &&
    sides.every((side) => side.failed === undefined && (side.typing || side.results.length === 0))
  );
}

/**
 * Why *sides* found nothing for *query*, in the words of the server. Two
 * reasons name their sides. A server of an older ish gives no reason, so
 * the text is then one of this client. A list that holds a result or a
 * failure needs no reason.
 */
export function whyNothing(sides: readonly SideResults[], query: string): Nothing[] {
  if (sides.some((side) => side.failed !== undefined || side.results.length > 0)) {
    return [];
  }
  const said = new Map<string, { onServer: boolean; nothing: Nothing }>();
  for (const { onServer, nothing } of sides) {
    if (nothing !== undefined && !said.has(nothing.text)) {
      said.set(nothing.text, { onServer, nothing });
    }
  }
  if (said.size === 0) {
    return [{ text: `No results for ${query}.`, step: "" }];
  }
  return [...said.values()].map(({ onServer, nothing }) =>
    said.size === 1
      ? nothing
      : { ...nothing, text: `${sentence(onServer ? THE_SERVER : THIS_MACHINE)}: ${nothing.text}` },
  );
}

/**
 * The candidates of the filter word that *value* ends in. An ordinary
 * word costs no call, and a failed call gives none.
 */
export async function candidatesFor(
  from: Searcher,
  value: string,
  root: string,
): Promise<string[]> {
  if (!isFilterWord(value)) {
    return [];
  }
  try {
    return (await from.complete(value, root)).candidates;
  } catch {
    return [];
  }
}

/**
 * Which query is the current one. A reply for an older query is dropped,
 * so typing fast never shows results for a word gone by.
 */
export class Latest {
  private generation = 0;

  /** Start a new one. The returned function says whether it is still the newest. */
  next(): () => boolean {
    const mine = ++this.generation;
    return () => mine === this.generation;
  }

  /** Make every one started before stale. */
  drop(): void {
    this.generation++;
  }
}

/** Run one call only after a pause of *ms*, so a keystroke starts no search of its own. */
export class Pause {
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor(private readonly ms: () => number) {}

  /** Run *run* after the pause, in place of the call that waits. */
  then(run: () => void): void {
    this.cancel();
    this.timer = setTimeout(() => {
      this.timer = undefined;
      run();
    }, this.ms());
  }

  /** Whether a call waits. */
  get waiting(): boolean {
    return this.timer !== undefined;
  }

  /** Forget the call that waits. */
  cancel(): void {
    clearTimeout(this.timer);
    this.timer = undefined;
  }
}
