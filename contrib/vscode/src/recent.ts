// The searches that the empty Search view offers again.
//
// They stay in the state of the workspace on this machine. The view
// sends one to a server only when the person runs it again.

/** How many searches the view keeps. */
export const RECENT_SEARCHES = 8;

/** *kept* with *query* first, each search once. An empty query is no search. */
export function remembered(kept: readonly string[], query: string): string[] {
  const text = query.trim();
  return text === "" ? [...kept] : [text, ...forgotten(kept, text)].slice(0, RECENT_SEARCHES);
}

/** *kept* with no *query*. */
export function forgotten(kept: readonly string[], query: string): string[] {
  return kept.filter((each) => each !== query);
}

/** The searches in *stored*, the value that the state of the workspace holds. */
export function readRecent(stored: unknown): string[] {
  return Array.isArray(stored)
    ? stored.filter((each): each is string => typeof each === "string" && each !== "")
    : [];
}
