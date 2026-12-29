// The words and the order of the keys of the two views.
//
// `src/ish/interfaces/vocabulary.py` gives them to every front end of
// ish. A page shows them before a server runs, so this module holds a
// copy, and `keys.test.ts` compares each one with the Python file.

/** What a key bar says of each shared action, in the order of the bar. */
export const BAR_LABELS = {
  OPEN: "open",
  COPY: "copy",
  ASK: "ask",
  COMPLETE: "complete",
  KEYS: "keys",
};

/** What the key card says of each shared action. */
export const HELP_LABELS = {
  OPEN: "open the highlighted result or source",
  COPY: "copy the place of the result, as path:line",
  ASK: "ask the question or the query, and read the answer in the chat",
  COMPLETE: "finish a filter word",
  KEYS: "show these keys",
};

/** The actions of a chat with their labels, in the order of the bar, after the shared ones. */
export const CHAT_ACTIONS = {
  STOP: "stop",
  COMMANDS: "commands",
  CHATS: "chats",
  NEW: "new",
  FILTERS: "filters",
  COPY_ANSWER: "copy answer",
  LARGE: "large",
};

/** What the key card says of each action of a chat. */
export const CHAT_HELP = {
  STOP: "stop the answer that runs",
  COMMANDS: "list the commands of the chat",
  CHATS: "list the kept chats, to open, pin, or delete one",
  NEW: "start a new chat",
  FILTERS: "filter the next questions by type and label",
  COPY_ANSWER: "copy the last answer",
  LARGE: "make the question field large, or small again",
};

/** The headings of the key card, in their order. */
export const HELP_GROUPS = {
  QUERY: "Query",
  QUESTION: "Question",
  RESULTS: "Results",
  SOURCES: "Sources",
  PREVIEW: "Preview",
  CHATS: "Chats",
  VIEW: "View",
  NORMAL: "Normal mode",
};

/** The key that asks from a query, and that sends a question too. */
export const ASK_KEY = "alt+Enter";

/** The key of the size of the question field. */
export const LARGE_KEY = "ctrl+g";

/** What the empty query field says. */
export const SEARCH_PLACEHOLDER = "Search, or narrow with lang:cpp type:doc under:/src/";

/** What a view says once *what*, such as `rows.py:68`, is copied. */
export function copied(what: string): string {
  return `Copied ${what}`;
}

/** *words* with a capital letter, as a tooltip starts. */
export function sentence(words: string): string {
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/**
 * One entry of a key bar: the key as the bar shows it, its label, what
 * the page presses for it, and what it does in a few words.
 */
export type BarKey = readonly [key: string, label: string, press: string, help: string];

/** *key*, as the key card writes it, in the short form of a key bar: `^y`, `↵`, `tab`. */
export function barKey(key: string): string {
  return key.replace("ctrl+", "^").replace("Enter", "↵").replace("Tab", "tab").replace("F1", "f1");
}

/**
 * The entries of a key bar: the shared actions that *shared* binds, then
 * the actions of a chat that *chat* binds. The order is that of every
 * front end. A page has no key that always stops an answer or lists the
 * commands, so its bar presses these two by their name.
 */
export function keyBar(
  shared: Partial<Record<keyof typeof BAR_LABELS, string>>,
  chat: Partial<Record<keyof typeof CHAT_ACTIONS, string>> = {},
): BarKey[] {
  const named: Record<string, string> = { STOP: "stop", COMMANDS: "commands" };
  const entries = <Name extends string>(
    keys: Partial<Record<Name, string>>, labels: Record<Name, string>, helps: Record<Name, string>,
  ) =>
    (Object.keys(labels) as Name[]).flatMap((name): BarKey[] => {
      const key = keys[name];
      return key === undefined ? [] : [[barKey(key), labels[name], named[name] ?? key, helps[name]]];
    });
  return [...entries(shared, BAR_LABELS, HELP_LABELS), ...entries(chat, CHAT_ACTIONS, CHAT_HELP)];
}
