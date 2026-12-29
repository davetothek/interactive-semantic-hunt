// Decide when a query is worth completing, and put a choice into it.
//
// The server finishes the word and names the candidates. This module
// only knows the four keys, so it can tell a filter word in progress
// from an ordinary word without a round trip, and can write a chosen
// candidate back into the query.

/** The filters a query may carry. The server reads these same words. */
const WORDS = ["lang:", "type:", "label:", "under:"];

// The Chat view runs the functions below as they are, through their
// text, with `WORDS` defined in its page. Each one uses nothing but its
// arguments and `WORDS`.

/** The filters a query may carry, as the page of the Chat view gets them. */
export const KEYS: readonly string[] = WORDS;

/**
 * The last word of *text*, which is what completion works on. Any white
 * space ends a word, because a question can have more than one line.
 */
export function lastWord(text: string): string {
  return text.split(/\s/).pop() ?? "";
}

/**
 * Whether the last word of *text* could be a filter word.
 *
 * True for a prefix of a key, such as `ty`, and for a key with its
 * value under way, such as `lang:cp`. False for an empty word and for
 * a word no key opens with, so an ordinary query costs no extra call.
 */
export function isFilterWord(text: string): boolean {
  const word = lastWord(text);
  if (word === "") {
    return false;
  }
  return WORDS.some((key) => key.startsWith(word) || word.startsWith(key));
}

/**
 * Replace the last word of *text* with *candidate*.
 *
 * A candidate for a value is written after its key, and a finished
 * value takes a space so the next word starts clean. A candidate that
 * is a key itself takes no space, because the value goes straight
 * after the colon.
 */
export function takeCandidate(text: string, candidate: string): string {
  const word = lastWord(text);
  const head = text.slice(0, text.length - word.length);
  const colon = word.indexOf(":");
  if (colon >= 0 && WORDS.includes(word.slice(0, colon + 1))) {
    return `${head}${word.slice(0, colon + 1)}${candidate} `;
  }
  return `${head}${candidate}`;
}

/**
 * The place where a page offers the filter words in *value*, for a cursor
 * at *at*: `text` ends with the word that the cursor is in or stands
 * before, so no word is cut. `gap` is the space that a chosen word needs.
 */
export function offerPlace(value: string, at: number): { text: string; gap: string } {
  const text = value.slice(0, at) + value.slice(at).split(/\s/)[0];
  return { text, gap: lastWord(text) === "" ? "" : " " };
}

/**
 * Whether *query* holds a word to ask about. A query of filters alone,
 * such as `type:code`, or with a key still to finish, such as `type:`,
 * has none, and neither has an empty query. This is the rule of
 * `asks_about` in `ish.interfaces.results`.
 */
export function asksAbout(query: string): boolean {
  return query
    .split(/\s+/)
    .some((word) => word !== "" && !KEYS.some((key) => word.startsWith(key)));
}
