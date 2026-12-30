// The chat of the Chat view: what the server replies, and what the view shows.
//
// The `chat` tool of `ish-mcp` answers one turn in a call, and a call
// with the id of the chat is a follow-up. This module reads a reply and
// builds the page. It knows nothing of the editor, so it needs no
// window to test.

import { candidateHtml, escapeHtml, slashHtml } from "./html";
import {
  ASK_KEY, type BarKey, CHAT_ACTIONS, CHAT_HELP, HELP_GROUPS, HELP_LABELS, keyBar, LARGE_KEY, sentence,
} from "./keys";
import {
  barsHtml, contextAttribute, type KeyGroup, keyCard, PARTS_CSS, PARTS_SCRIPT, rowActions, TOAST_HTML,
} from "./parts";
import { creditLine, lineSpan, pageOf, whereOf } from "./results";
import { ACCENT_CSS } from "./style";
import { EDIT_KEYS, editingScript, MODE_HTML, PAGE_KEYS_SCRIPT, VIM_CSS } from "./vim";
import { KEYS, isFilterWord, lastWord, offerPlace, takeCandidate } from "./completion";
import type { ChatCommand } from "./server";
import { nextSideName, THE_SERVER, THIS_MACHINE } from "./side";
import type { Mode } from "./source";

/** The first version of ish whose server has the `chat` tool. */
export const NEEDS_ISH = "0.18.0";

/** The source of one `[n]` marker of a reply. */
export interface Cited {
  n: number;
  /** The path from the tree the chat is about. */
  path: string;
  symbol: string;
  type: string;
  /** A link to the source: a file of this machine, or a page of a server. */
  url: string;
  /** The first line of the source, when it has lines. */
  line?: number;
  /** The last line of the source, when it has lines. */
  end?: number;
  /** The lines that name a source without lines, such as a page, to the server. */
  lines?: [number, number];
  /** Whom the text comes from and its license, when the source asks for a credit. */
  credit?: string;
  /** The address of the web page that is the original, which opens in the browser. */
  page?: string;
}

/**
 * One source of a turn. A cited source has the number of its marker,
 * and the start of its text for its card. A source the answer read and
 * did not cite has the number 0.
 */
export interface Source extends Cited {
  cited: boolean;
  /** The start of the text of the source, which the card of a citation shows. */
  text?: string;
}

/**
 * What a server sends in `_meta` beside a turn. A server older than
 * these parts sends none of them, and the view shows the turn without.
 */
export interface TurnMeta {
  /** How the turn stands to the last one: `new`, `replace`, `same`, or `again`. */
  standing?: string;
  /** One line of what the answer took: its time, model, reads, and cost. */
  footer?: string;
  /** Each step of the answer, in a few words, as it reads after it ran. */
  steps: string[];
  /** Every source the answer read, the cited ones first. */
  sources: Source[];
  /** The filters the chat runs its next searches under. */
  filters?: Filters;
  /** The model that answers the next questions, or empty for the default. */
  model?: string;
  /** The models a chat may choose, the default first. Only `/model` gives them. */
  models?: string[];
}

/** One turn, as the `chat` tool replies. */
export interface ChatReply {
  /** The id of the chat, which a follow-up passes. */
  chat: string;
  /** The reply as Markdown, with `[n]` markers and no list of sources. */
  text: string;
  cited: Cited[];
  /** The queries this turn searched for. */
  searched: string[];
  /** The name of the server that searched, when a server did. */
  host?: string;
  /** The text of a partial answer: the tree has no index, and the sources beside it answered. */
  note?: string;
  /** What the server sent in `_meta`, when it sent anything. */
  meta?: TurnMeta;
}

/** What a command that steers a chat replies. */
export interface Said {
  /** The id of the chat, or undefined when the call named none and none is kept. */
  chat?: string;
  /** The line to show, such as `Filters: type:code`. */
  said?: string;
  /** The question to change, which `/edit` alone gives. */
  question?: string;
  filters?: Filters;
  model?: string;
  models?: string[];
  /** The name of the server that searched, when a server did. */
  host?: string;
  /** What the counts of `/about` leave out. */
  note?: string;
}

/** The note of a turn: how it was asked, then the note of the reply. */
export function turnNote(asked: string | undefined, replied: string | undefined): string | undefined {
  const parts = [asked, replied].filter((part): part is string => part !== undefined);
  return parts.length > 0 ? parts.join(" ") : undefined;
}

/** One turn, as the view shows it. */
export interface Turn {
  question: string;
  /** The reply as HTML, or undefined while the answer is on its way. */
  html?: string;
  /** The reply as Markdown, which Copy puts on the clipboard. */
  markdown?: string;
  cited: Cited[];
  searched: string[];
  /** Why the turn has no answer, when it has none. */
  error?: string;
  /** A word on how the turn was asked, such as that the chat started again. */
  note?: string;
  /** Each step of the answer, in a few words, when the server reports them. */
  steps?: string[];
  /** One line of what the answer took, when the server reports it. */
  footer?: string;
  /** Every source the answer read, the cited ones first, when the server reports them. */
  sources?: Source[];
  /** Whether a person stopped the answer. */
  stopped?: boolean;
}

/**
 * What `/about` said. It is no turn, so a command about the last answer
 * passes over it.
 */
export interface Aside {
  /** The line that the person sent. */
  line: string;
  /** The reply as HTML, or undefined while the server counts. */
  html?: string;
  /** Why the server says nothing. */
  error?: string;
  /** What the counts leave out. */
  note?: string;
  /** How many turns stand above it. */
  after: number;
}

/** The types, labels, and path that narrow each question of the view. */
export interface Filters {
  types: string[];
  labels: string[];
  /** A path, as `under:` takes it, or empty. */
  under?: string;
}

/** One chat of the view: its tree, its side, and its turns. */
export interface Conversation {
  root: string;
  /** Whether it reads the tree on this machine, and not a server. */
  local: boolean;
  /** The setting of the side when the view started the chat or opened it. */
  mode?: Mode;
  turns: Turn[];
  /** What each `/about` said, in the order the person sent them. */
  asides?: Aside[];
  /** The id of the chat on the server, once the first reply gave it. */
  chat?: string;
  /** The name of the server it asks, once a reply gave it. */
  host?: string;
  /** When it started, in milliseconds. */
  started: number;
  /** The model `/model` chose, when it is not the default. */
  model?: string;
  /** The models `/model` named, the default first. */
  models?: string[];
  /**
   * The start of the server that holds `model`, as `IshServer.starts`
   * counts it, or undefined while no chat of the server holds it. A
   * server holds the model of a chat in memory alone, so a start since
   * then lost it.
   */
  modelStarts?: number;
}

/**
 * Whether the server, at its start *starts*, uses the model the chat
 * chose. The chip of the model shows only then, so it never names a
 * model the server does not use.
 */
export function modelHeld(chat: Pick<Conversation, "model" | "modelStarts">, starts: number): boolean {
  return chat.model !== undefined && chat.modelStarts === starts;
}

/**
 * Say where the next question goes. A chat in view names its own tree
 * or server. With no chat, name the side a new chat reads: *next* when
 * it is known, else what the setting *mode* says. The line is on the
 * screen before a question goes, so none goes to a server unseen.
 */
export function placeLine(
  chat: Pick<Conversation, "local" | "host"> | undefined,
  folder: string,
  mode: Mode,
  next?: boolean,
): string {
  if (chat !== undefined) {
    if (chat.local) {
      return `${THIS_MACHINE}: ${folder}`;
    }
    return chat.host === undefined ? THE_SERVER : `${THE_SERVER} ${chat.host}`;
  }
  return `the next question goes to ${nextSideName(mode, next)}`;
}

/** How many chats the view keeps, which is how many the server keeps. */
export const MAX_KEPT = 16;

/** One chat that ish kept on this machine, as the `chats` tool lists it. */
export interface Kept {
  chat: string;
  title: string;
  questions: number;
  updated: number;
  /** Whether a person pinned the chat. An older ish names no pin. */
  pinned: boolean;
}

/** A change of a kept chat that the `action` argument of the `chats` tool makes. */
export type KeptAction = "pin" | "unpin" | "delete";

/** The newest version of ish whose `chats` tool changes no chat. */
export const CHAT_ACTIONS_AFTER = "0.21.0";

/** What to tell a person whose ish cannot pin or delete a kept chat. */
export function chatActionAdvice(): string {
  return (
    `To pin or delete a chat, the view needs an ish newer than ${CHAT_ACTIONS_AFTER}. ` +
    "Update it, for example with: uv tool upgrade interactive-semantic-hunt"
  );
}

/**
 * Read the reply of the `chats` tool with an `action`. Return what
 * changed, or undefined when the reply names no change: an older ish
 * ignores the argument it does not know, and lists the chats instead.
 */
export function parseChanged(reply: string): { pinned?: boolean; deleted?: boolean } | undefined {
  let parsed: unknown;
  try {
    parsed = JSON.parse(reply);
  } catch {
    return undefined;
  }
  const changed = parsed as { pinned?: unknown; deleted?: unknown } | null;
  if (typeof changed?.pinned === "boolean") {
    return { pinned: changed.pinned };
  }
  if (changed?.deleted === true) {
    return { deleted: true };
  }
  return undefined;
}

/** One turn of a kept chat, as the `chats` tool gives it with a `chat`. */
export interface KeptTurn {
  question: string;
  /** The answer as Markdown, with its sources at the end. */
  answer: string;
}

/** Read the reply of the `chats` tool with no `chat`: each kept chat. */
export function parseKept(reply: string): Kept[] {
  let parsed: unknown;
  try {
    parsed = JSON.parse(reply);
  } catch {
    return [];
  }
  const chats = (parsed as { chats?: unknown } | null)?.chats;
  if (!Array.isArray(chats)) {
    return [];
  }
  return chats
    .filter((entry): entry is Kept =>
      typeof entry === "object" && entry !== null &&
      typeof (entry as { chat?: unknown }).chat === "string" &&
      typeof (entry as { title?: unknown }).title === "string",
    )
    .map((entry) => ({
      chat: entry.chat,
      title: entry.title,
      questions: typeof entry.questions === "number" ? entry.questions : 0,
      updated: typeof entry.updated === "number" ? entry.updated : 0,
      pinned: entry.pinned === true,
    }));
}

/** Read the reply of the `chats` tool with a `chat`: its turns. */
export function parseKeptTurns(reply: string): KeptTurn[] {
  let parsed: unknown;
  try {
    parsed = JSON.parse(reply);
  } catch {
    return [];
  }
  const turns = (parsed as { turns?: unknown } | null)?.turns;
  if (!Array.isArray(turns)) {
    return [];
  }
  return turns
    .filter((turn): turn is KeptTurn =>
      typeof turn === "object" && turn !== null &&
      typeof (turn as { question?: unknown }).question === "string" &&
      typeof (turn as { answer?: unknown }).answer === "string",
    )
    .map((turn) => ({ question: turn.question, answer: turn.answer }));
}

/**
 * The chats of one window, so a person can go back to an earlier one.
 * ish keeps each chat on this machine as well, and the `chats` tool
 * lists them, so a chat of an earlier window opens again here.
 */
export class ChatBook {
  private kept: Conversation[] = [];
  private shown: Conversation | undefined;

  /** The chat in view, or undefined before the first question. */
  get current(): Conversation | undefined {
    return this.shown;
  }

  /** Start a chat about *root*, and show it. Let go of the oldest past the bound. */
  start(root: string, local: boolean, now: number): Conversation {
    const made: Conversation = { root, local, turns: [], started: now };
    this.kept.push(made);
    this.kept = this.kept.slice(-MAX_KEPT);
    this.shown = made;
    return made;
  }

  /** Show no chat, so the next question starts one. Keep the chats that have turns. */
  leave(): void {
    this.shown = undefined;
  }

  /** The chats that have a question, newest first. */
  list(): Conversation[] {
    return this.kept.filter((chat) => chat.turns.length > 0).reverse();
  }

  /** Show *chat* again. */
  open(chat: Conversation): void {
    if (this.kept.includes(chat)) {
      this.shown = chat;
    }
  }

  /** The chat of this window with the id *id* that a server gave, if any. */
  find(id: string): Conversation | undefined {
    return this.kept.find((chat) => chat.chat === id);
  }

  /**
   * Let go of the chat of this window with the id *id*, which ish
   * deleted. Return true when it was the chat in view: the view then
   * shows no chat, so the next question starts a new one, as in every
   * other chat of ish.
   */
  forget(id: string): boolean {
    const shown = this.shown?.chat === id;
    this.kept = this.kept.filter((chat) => chat.chat !== id);
    if (shown) {
      this.shown = undefined;
    }
    return shown;
  }

  /** Take *chat*, a kept chat read again, and show it. */
  adopt(chat: Conversation): void {
    this.kept.push(chat);
    this.kept = this.kept.slice(-MAX_KEPT);
    this.shown = chat;
  }
}

/** The first question of a chat, as the name of the chat in a list. */
export function titleOf(chat: Conversation, width = 60): string {
  const first = chat.turns[0]?.question.replace(/\s+/g, " ").trim() ?? "";
  return first.length > width ? `${first.slice(0, width - 1)}…` : first;
}

/** The filters as the arguments of a call: each one only when it names a value. */
export function filterArgs(filters: Filters): Record<string, string[] | string> {
  const args: Record<string, string[] | string> = {};
  if (filters.types.length > 0) {
    args.type = [...filters.types];
  }
  if (filters.labels.length > 0) {
    args.label = [...filters.labels];
  }
  if (filters.under !== undefined && filters.under !== "") {
    args.under = filters.under;
  }
  return args;
}

/** The filters as the words a query takes, or nothing with no filter. */
export function filtersLine(filters: Filters): string {
  return [
    ...filters.types.map((name) => `type:${name}`),
    ...filters.labels.map((name) => `label:${name}`),
    ...(filters.under ? [`under:${filters.under}`] : []),
  ].join(" ");
}

/** The filter a command of a chat sets: `type`, `label`, or `under`. */
export type FilterWord = "type" | "label" | "under";

/**
 * The filters of the view after a command of a chat set the filter
 * *word*: that filter as the server holds it, and the others as they
 * are. Each command sets one filter, so the others stay with the view.
 */
export function adopted(filters: Filters, word: FilterWord, held: Filters): Filters {
  if (word === "type") {
    return { ...filters, types: [...held.types] };
  }
  if (word === "label") {
    return { ...filters, labels: [...held.labels] };
  }
  return { ...filters, under: held.under ?? "" };
}

/**
 * The command that clears one value of a filter: the command of the
 * filter with the values that stay, or with none to clear it.
 */
export function withoutValue(filters: Filters, word: FilterWord, value: string): string {
  const left = word === "type"
    ? filters.types.filter((name) => name !== value)
    : word === "label"
      ? filters.labels.filter((name) => name !== value)
      : [];
  return [`/${word}`, ...left].join(" ");
}

/**
 * The word the chip of the side shows: where the chat in view asks, or
 * where a new chat asks. `placeLine` gives the whole sentence.
 */
export function sideWord(
  chat: Pick<Conversation, "local"> | undefined,
  mode: Mode,
  next?: boolean,
): string {
  return chat === undefined ? nextSideName(mode, next) : nextSideName(mode, chat.local);
}

/** One value a filter can take, and how many chunks have it. */
export interface Listed {
  name: string;
  chunks: number;
}

/** Read the reply of the `list` tool: each name, with its count of chunks. */
export function parseListing(reply: string): Listed[] {
  let parsed: unknown;
  try {
    parsed = JSON.parse(reply);
  } catch {
    return [];
  }
  const entries = (parsed as { entries?: unknown } | null)?.entries;
  if (!Array.isArray(entries)) {
    return [];
  }
  return entries
    .filter((entry): entry is { name: string; chunks?: unknown } =>
      typeof entry === "object" && entry !== null && typeof (entry as { name?: unknown }).name === "string",
    )
    .map((entry) => ({
      name: entry.name,
      chunks: typeof entry.chunks === "number" ? entry.chunks : 0,
    }));
}

/** Whether *message* says the server no longer holds the chat of a follow-up. */
export function chatIsGone(message: string): boolean {
  return /No chat .* is open/.test(message);
}

/** Whether *message* says the server asks for a sign-in. */
export function needsLogin(message: string): boolean {
  return message.includes("ish remote login");
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function citedOf(value: unknown): Cited | undefined {
  if (typeof value !== "object" || value === null) {
    return undefined;
  }
  const entry = value as Record<string, unknown>;
  if (typeof entry.n !== "number" || typeof entry.path !== "string") {
    return undefined;
  }
  const cited: Cited = {
    n: entry.n,
    path: entry.path,
    symbol: text(entry.symbol),
    type: text(entry.type),
    url: text(entry.url),
  };
  if (typeof entry.credit === "string" && entry.credit !== "") {
    cited.credit = entry.credit;
  }
  const page = pageOf(entry.page);
  if (page !== undefined) {
    cited.page = page;
  }
  const where = whereOf(entry);
  if (where.startLine !== undefined) {
    cited.line = where.startLine;
    cited.end = where.endLine;
  }
  if (where.lines !== undefined) {
    cited.lines = where.lines;
  }
  return cited;
}

/** One source of `_meta`: a cited one with its number, or a read one with none. */
function sourceOf(value: unknown): Source | undefined {
  if (typeof value !== "object" || value === null) {
    return undefined;
  }
  const entry = value as Record<string, unknown>;
  const cited = citedOf({ ...entry, n: typeof entry.n === "number" ? entry.n : 0 });
  if (cited === undefined) {
    return undefined;
  }
  const source: Source = { ...cited, cited: entry.cited === true && cited.n > 0 };
  if (typeof entry.text === "string" && entry.text !== "") {
    source.text = entry.text;
  }
  return source;
}

function strings(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}

/** The filters of `_meta`, or undefined when there are none. */
function filtersOf(value: unknown): Filters | undefined {
  if (typeof value !== "object" || value === null) {
    return undefined;
  }
  const entry = value as Record<string, unknown>;
  return { types: strings(entry.type), labels: strings(entry.label), under: text(entry.under) };
}

/**
 * Read the `_meta` of a reply of the `chat` tool. A server older than
 * these parts sends no `_meta`, and the view shows a turn without them.
 */
export function parseMeta(meta: unknown): TurnMeta | undefined {
  if (typeof meta !== "object" || meta === null) {
    return undefined;
  }
  const data = meta as Record<string, unknown>;
  const steps = Array.isArray(data.steps) ? data.steps : [];
  const sources = Array.isArray(data.sources) ? data.sources : [];
  const read: TurnMeta = {
    steps: steps
      .map((step) => (step as { done?: unknown } | null)?.done)
      .filter((done): done is string => typeof done === "string" && done !== ""),
    sources: sources.map(sourceOf).filter((entry): entry is Source => entry !== undefined),
  };
  if (typeof data.standing === "string") {
    read.standing = data.standing;
  }
  const footer = (data.footer as { line?: unknown } | null | undefined)?.line;
  if (typeof footer === "string" && footer !== "") {
    read.footer = footer;
  }
  const filters = filtersOf(data.filters);
  if (filters !== undefined) {
    read.filters = filters;
  }
  if (typeof data.model === "string") {
    read.model = data.model;
  }
  if (Array.isArray(data.models)) {
    read.models = strings(data.models);
  }
  return read;
}

/**
 * Read the reply of the `chat` tool, and its `_meta` when the server
 * sent one. Throw for text that is not a reply, so a server that writes
 * badly reads as an error and not as an answer.
 */
export function parseReply(reply: string, meta?: unknown): ChatReply {
  let parsed: unknown;
  try {
    parsed = JSON.parse(reply);
  } catch {
    throw new Error("the server sent a reply that is not JSON");
  }
  const data = (parsed ?? {}) as Record<string, unknown>;
  if (typeof data.chat !== "string" || data.chat === "" || typeof data.text !== "string") {
    throw new Error("the server sent a reply with no chat in it");
  }
  const cited = Array.isArray(data.cited) ? data.cited : [];
  const searched = Array.isArray(data.searched) ? data.searched : [];
  const read: ChatReply = {
    chat: data.chat,
    text: data.text,
    cited: cited.map(citedOf).filter((entry): entry is Cited => entry !== undefined),
    searched: searched.filter((query): query is string => typeof query === "string"),
  };
  const host = (data.server as { host?: unknown } | null | undefined)?.host;
  if (typeof host === "string" && host !== "") {
    read.host = host;
  }
  if (typeof data.note === "string" && data.note !== "") {
    read.note = data.note;
  }
  const extra = parseMeta(meta);
  if (extra !== undefined) {
    read.meta = extra;
  }
  return read;
}

/**
 * Read the reply of a command that steers a chat, or of `/edit` alone.
 * A command with no chat keeps none, so its reply names none. Throw for
 * text that is not such a reply.
 */
export function parseSaid(reply: string, meta?: unknown): Said {
  let parsed: unknown;
  try {
    parsed = JSON.parse(reply);
  } catch {
    throw new Error("the server sent a reply that is not JSON");
  }
  if (typeof parsed !== "object" || parsed === null) {
    throw new Error("the server sent a reply that is no object");
  }
  const data = parsed as Record<string, unknown>;
  const said: Said = {};
  if (typeof data.chat === "string" && data.chat !== "") {
    said.chat = data.chat;
  }
  if (typeof data.said === "string") {
    said.said = data.said;
  }
  if (typeof data.question === "string") {
    said.question = data.question;
  }
  const host = (data.server as { host?: unknown } | null | undefined)?.host;
  if (typeof host === "string" && host !== "") {
    said.host = host;
  }
  if (typeof data.note === "string") {
    said.note = data.note;
  }
  const extra = parseMeta(meta);
  if (extra?.filters !== undefined) {
    said.filters = extra.filters;
  }
  if (extra?.model !== undefined) {
    said.model = extra.model;
  }
  if (extra?.models !== undefined) {
    said.models = extra.models;
  }
  return said;
}

/**
 * Whether *message* is the refusal of a model that the chat does not
 * offer, as `no_such_model()` of `src/ish/application/chat.py` writes it.
 */
export function refusesModel(message: string): boolean {
  return message.includes("is no model of this chat");
}

/**
 * Whether *message* is the refusal of a server that has no `chat` tool:
 * an ish from before `NEEDS_ISH`.
 */
export function lacksChat(message: string): boolean {
  return message.includes("Unknown tool: chat");
}

/** What to tell a person whose ish has no `chat` tool. */
export function updateAdvice(): string {
  return (
    `The chat needs ish ${NEEDS_ISH} or later. Update it, for example with: ` +
    "uv tool upgrade interactive-semantic-hunt"
  );
}

/** The newest version of ish whose `chat` tool takes no command. */
export const COMMANDS_AFTER = "0.20.0";

/**
 * Whether *message* is the refusal of a server whose `chat` tool takes
 * no command. Such a server ignores the `command` argument, and asks
 * for the question that the call does not hold.
 */
export function lacksCommands(message: string): boolean {
  return message.includes("The 'question' argument is required");
}

/** What to tell a person whose ish takes no command of a chat. */
export function commandAdvice(): string {
  return (
    `The commands of the chat need an ish newer than ${COMMANDS_AFTER}. Update it, ` +
    "for example with: uv tool upgrade interactive-semantic-hunt"
  );
}

/** The first word of a command line, and the rest of the line. */
export function commandOf(line: string): [string, string] {
  const trimmed = line.trim();
  const space = trimmed.search(/\s/);
  return space < 0 ? [trimmed, ""] : [trimmed.slice(0, space), trimmed.slice(space).trim()];
}

/** One command the text box of the view completes. */
export interface SlashCommand {
  cmd: string;
  what: string;
  /** What the command takes, such as `NAME`, when it takes something. */
  argument?: string;
}

/**
 * The commands the view runs, in the order the completion lists them,
 * with the words the view shows when the server gives no list.
 *
 * An ish newer than 0.21.0 gives the commands of a chat in the `chats`
 * listing, from `CHAT_COMMANDS` of `src/ish/interfaces/conversation.py`,
 * and the view shows those of them that it runs, in the words of ish.
 * An older ish gives none, so the view shows this list.
 */
export const SLASH_COMMANDS: readonly SlashCommand[] = [
  { cmd: "/retry", what: "Ask the last question again with a new search" },
  { cmd: "/edit", what: "Change the last question, and answer it in its place" },
  { cmd: "/model", what: "Answer with another model" },
  { cmd: "/type", what: "Narrow the next searches to a type, such as code or doc" },
  { cmd: "/label", what: "Narrow the next searches to a label" },
  { cmd: "/under", what: "Narrow the next searches to a path" },
  { cmd: "/more", what: "Show the full answer of a brief one" },
  { cmd: "/new", what: "Start a new chat" },
];

/** The command that says what the tree holds. */
export const ABOUT = "/about";

/** What the view runs only for a server that lists it, because an older ish has none. */
const NEEDS_THE_LIST: readonly string[] = [ABOUT];

/**
 * The commands the completion lists: those of *listed*, the list of the
 * server, that the view runs, in the order and the words of the server.
 * With no list of the server, the view's own list. `/model` adds the
 * models it named, when it named them.
 */
export function slashCommands(
  models: readonly string[] = [],
  listed?: readonly ChatCommand[],
): SlashCommand[] {
  const runs = new Set([...SLASH_COMMANDS.map((entry) => entry.cmd), ...NEEDS_THE_LIST]);
  const shown: readonly SlashCommand[] =
    listed === undefined
      ? SLASH_COMMANDS
      : listed
          .filter((entry) => runs.has(entry.name))
          .map((entry) =>
            entry.argument === ""
              ? { cmd: entry.name, what: entry.description }
              : { cmd: entry.name, what: entry.description, argument: entry.argument },
          );
  return shown.map((entry) =>
    entry.cmd === "/model" && models.length > 0
      ? { ...entry, what: `${entry.what}: ${models.join(", ")}` }
      : { ...entry },
  );
}

/** The title of the button of the size. The page takes the key itself. */
const LARGE_TITLE = `${sentence(CHAT_HELP.LARGE)} (${LARGE_KEY})`;

/** What the view says to a question that a person sends while an answer runs. */
export const WAIT = "Wait for the reply to finish.";

/** What the view says to a click on `commands` with a text in the field. */
export const NOT_EMPTY = "A command starts the text. Clear the field first.";

/** What the page says to a click on an example question while the field holds a text. */
export const KEEPS_TEXT = "The field holds a text. Clear it first.";

/**
 * The key bar, in the order of every chat of ish. The page shows `stop`
 * while an answer runs, and `ask` at each other time.
 */
export const CHAT_BAR: readonly BarKey[] = keyBar(
  { ASK: "Enter", COMPLETE: "Tab", KEYS: "F1" },
  { STOP: "Enter", COMMANDS: "/", LARGE: LARGE_KEY },
);

/**
 * *bar* with a second `stop` that names no key. The page shows it in place
 * of the first while the field holds a text, because Enter then stops nothing.
 */
function withBareStop(bar: readonly BarKey[]): BarKey[] {
  return bar.flatMap((entry): BarKey[] => {
    const [, label, press, help] = entry;
    return label === CHAT_ACTIONS.STOP ? [entry, ["", label, press, help]] : [entry];
  });
}

/** The key bar of each mode of the keymap `vim`. */
export const CHAT_VIM_BAR: { insert: readonly BarKey[]; normal: readonly BarKey[] } = {
  insert: [["esc", "normal", "Escape", "go to the normal mode"], ...CHAT_BAR],
  normal: [
    ["i a", "insert", "i", "type at the cursor, or after it"],
    ["w b", "word", "w", "move by word"],
    ["cw", "change", "c w", "change the word at the cursor"],
    ["dd", "clear", "d d", "delete the line"],
    ...CHAT_BAR.filter(([, label]) => label === "ask" || label === CHAT_ACTIONS.STOP),
    ["?", "keys", "?", HELP_LABELS.KEYS],
  ],
};

/** Every key of the view, as the key card lists them. */
export const CHAT_KEYS: readonly KeyGroup[] = [
  {
    title: HELP_GROUPS.QUESTION,
    keys: [
      [`Enter, ${ASK_KEY}`, HELP_LABELS.ASK],
      ["Shift+Enter", "start a new line"],
      ["Tab", HELP_LABELS.COMPLETE],
      ["Enter", `${CHAT_HELP.STOP}, from an empty field`],
      ["/", CHAT_HELP.COMMANDS],
      [LARGE_KEY, CHAT_HELP.LARGE],
      ["↑ ↓", "choose in a list. Tab takes the entry"],
      ["Esc", "close a list, or cancel an edit"],
    ],
    vim: EDIT_KEYS,
  },
  {
    title: HELP_GROUPS.SOURCES,
    keys: [
      ["click, Enter", HELP_LABELS.OPEN],
      ["ctrl+Enter, cmd+Enter", "open the source with the focus to the side"],
      ["ctrl+y", "copy the place of the source with the focus, as path:line"],
      ["right click", "show the menu of the source"],
    ],
    vim: [
      ["J K", "select the next or the previous source"],
      ["]f [f", "the sources of the next or the previous answer"],
      ["o", "open the selected source"],
      ["ctrl+Enter ctrl+y", "open the selected source to the side, or copy its place"],
    ],
  },
  {
    title: HELP_GROUPS.CHATS,
    keys: [
      ["/new", CHAT_HELP.NEW],
      ["/type /label", CHAT_HELP.FILTERS],
    ],
    vim: [["yy", CHAT_HELP.COPY_ANSWER]],
  },
  {
    title: HELP_GROUPS.VIEW,
    keys: [["F1", HELP_LABELS.KEYS]],
    vim: [
      ["j k", "move a line, and scroll the chat from the first or last line"],
      ["gg G", "the start or the end of the chat"],
      ["ctrl+d ctrl+u", "scroll the chat half a page"],
      ["?", HELP_LABELS.KEYS],
    ],
  },
];

// The page runs the functions below as they are, through their text, so
// each one uses nothing but its arguments and `escapeHtml`. The ones
// of `completion.ts` can use `WORDS`, which the page defines, and each other.

/** The commands that complete *typed*: a word that starts with a slash, and no space. */
export function slashMatches(typed: string, commands: readonly SlashCommand[]): SlashCommand[] {
  if (!typed.startsWith("/") || /\s/.test(typed)) {
    return [];
  }
  const word = typed.toLowerCase();
  return commands.filter((entry) => entry.cmd.startsWith(word));
}

/**
 * The reply without the heading that repeats the question. The view
 * shows the question in a line of its own.
 */
export function bodyOf(reply: string, question: string): string {
  const [first = "", ...rest] = reply.split("\n");
  if (first.replace(/^#+\s*/, "").trim() === question.trim() && first.startsWith("#")) {
    return rest.join("\n").replace(/^\n+/, "");
  }
  return reply;
}

/** Where a source is, as a person reads it: `path:12-27`, or the path alone. */
export function sourceLabel(cited: Cited): string {
  if (cited.line === undefined) {
    return cited.path;
  }
  return `${cited.path}:${lineSpan(cited.line, cited.end)}`;
}

/** Whether a search ran for other words than the question itself. */
export function searchedElse(turn: Pick<Turn, "question" | "searched">): boolean {
  return turn.searched.some((query) => query.trim() !== turn.question.trim());
}

/**
 * The tag *tag* with no `data-` attribute. Read the attributes one by
 * one, each value whole, so a `data-` in a value of another attribute
 * stays text of that value.
 */
function withoutData(tag: string): string {
  return tag.replace(
    /(\s+)([^\s=>"'/]+)(\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>"']+))?/g,
    (attribute: string, _space: string, name: string) =>
      name.toLowerCase().startsWith("data-") ? "" : attribute,
  );
}

/**
 * Make each `[n]` marker of *html* a chip that links to source *n*, for
 * the markers up to *count*. Leave the text of code as it is. Take each
 * `data-` attribute out of the tags: a model writes the answer, and the
 * page acts on a `data-` attribute, so only the chips here carry one.
 */
export function linkCitations(html: string, count: number): string {
  let code = 0;
  return html
    // A tag ends at a `>` outside its quotes: a `>` in a value is text.
    .split(/(<(?:[^>"']|"[^"]*"|'[^']*')*>)/)
    .map((piece) => {
      if (piece.startsWith("<")) {
        if (/^<(pre|code)\b/i.test(piece)) {
          code++;
        } else if (/^<\/(pre|code)\b/i.test(piece)) {
          code = Math.max(0, code - 1);
        }
        return withoutData(piece);
      }
      if (code > 0) {
        return piece;
      }
      return piece.replace(/\[(\d+)\]/g, (marker, digits: string) => {
        const n = Number(digits);
        return n >= 1 && n <= count
          ? `<a class="chip" href="#" data-cite="${n}" aria-label="Source ${n}">${n}</a>`
          : marker;
      });
    })
    .join("");
}

// The icons of the page. Each one draws a codicon of VS Code in the
// color of the text around it, so the page loads no font.
const ICON_CHECK =
  '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8.5 6.5 12 13 4.5"/></svg>';
const ICON_CLOSE =
  '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M4.5 4.5l7 7M11.5 4.5l-7 7"/></svg>';
const ICON_LOADING =
  '<svg class="icon spin" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2.5a5.5 5.5 0 1 1-5.5 5.5"/></svg>';
export const ICON_SEND =
  '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 13V3M3.5 7.5 8 3l4.5 4.5"/></svg>';
const ICON_LARGE =
  '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true">' +
  '<path d="M9.5 3H13v3.5M13 3 9 7M6.5 13H3V9.5M3 13l4-4"/></svg>';
export const ICON_STOP =
  '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><rect x="4" y="4" width="8" height="8" rx="1" class="solid"/></svg>';

/** Every source of *turn*, the cited ones first: from the server, or else the cited ones. */
export function sourcesOf(turn: Pick<Turn, "sources" | "cited">): Source[] {
  return turn.sources ?? turn.cited.map((cited) => ({ ...cited, cited: true }));
}

/** The steps of an answer as one line: each step once, in the order they ran. */
export function stepsLine(steps: readonly string[]): string {
  return steps.filter((step, index) => step !== steps[index - 1]).join(" · ");
}

/** What the button that opens the cited sources of a turn says. */
export function openCitedLabel(count: number): string {
  return count === 1 ? "Open the cited" : `Open the ${count} cited`;
}

/** The file name of a source and its first line, as the card names it. */
function shortLabel(source: Cited): string {
  const name = source.path.split("/").pop() ?? source.path;
  return source.line === undefined ? name : `${name}:${source.line}`;
}

/** The name of a source in a list: its symbol, or the file name when it has none. */
function nameOf(source: Cited): string {
  return source.symbol !== "" ? source.symbol : source.path.split("/").pop() ?? source.path;
}

/**
 * The card of each cited source of a turn, hidden. The page shows a
 * copy of one beside its chip while the pointer or the focus is on it.
 */
function cardsHtml(turn: Turn, index: number): string {
  return sourcesOf(turn)
    .filter((source) => source.cited)
    .map((source) => {
      const text = source.text === undefined
        ? ""
        : `<pre class="card-text">${escapeHtml(source.text)}</pre>`;
      return (
        `<div class="card-source" id="card-${index}-${source.n}" hidden>` +
        `<div class="card-head"><span class="chip on">${source.n}</span>` +
        `<span class="card-name">${escapeHtml(nameOf(source))}</span>` +
        `<span class="dim">${escapeHtml(shortLabel(source))}</span><span class="spacer"></span>` +
        `<a class="open" href="#" data-turn="${index}" data-cite="${source.n}">` +
        `${source.page === undefined ? "Open" : "Open the page"}</a></div>` +
        `${text}</div>`
      );
    })
    .join("");
}

/** The line of each different credit of *sources*, in their order. */
function creditLines(sources: readonly Cited[]): string[] {
  const credits = sources.flatMap((source) => (source.credit === undefined ? [] : [source.credit]));
  return [...new Set(credits)].map(creditLine);
}

/**
 * What Copy gives of a turn: its Markdown, and below it the credit of
 * each cited source. A kept answer holds its credits already.
 */
export function copyOf(markdown: string, cited: readonly Cited[]): string {
  const credits = creditLines(cited);
  return credits.length === 0 ? markdown : `${markdown.trimEnd()}\n\n${credits.join("\n\n")}\n`;
}

/** The headings of the list of sources in a kept answer. */
const SOURCES_HEADINGS = ["## Sources", "## Closest sources"];

/**
 * The Markdown of a kept answer with each credit below its sources escaped.
 * A credit is a text of its source and no Markdown, so the renderer shows
 * it as it is, as the page shows the credit of a new answer.
 */
export function withPlainCredits(markdown: string): string {
  let listing = false;
  return markdown
    .split("\n")
    .map((line) => {
      if (line.startsWith("## ")) {
        listing = SOURCES_HEADINGS.includes(line);
      }
      return listing && line.startsWith(creditLine(""))
        ? line.replace(/[!-/:-@[-`{-~]/g, "\\$&")
        : line;
    })
    .join("\n");
}

/** The sources of one turn: the cited ones, then the ones the answer read. */
function sourcesHtml(turn: Turn, index: number): string {
  const all = sourcesOf(turn);
  if (all.length === 0) {
    return "";
  }
  const row = (source: Source, at: number) => {
    const chip = source.cited
      ? `<span class="chip">${source.n}</span>`
      : '<span class="chip blank"></span>';
    const data = ` data-turn="${index}" data-source="${at}"`;
    const menu = contextAttribute({ ishView: "chat", turn: index, source: at });
    return (
      `<div class="source"${menu}><a class="row${source.cited ? "" : " read"}" href="#" data-turn="${index}" ` +
      `data-source="${at}">${chip}<span class="row-name${source.type === "doc" ? " prose" : ""}">` +
      `${escapeHtml(nameOf(source))}</span>` +
      `<span class="dim row-where">${escapeHtml(sourceLabel(source))}</span>` +
      `<span class="spacer"></span><span class="dim row-type">${escapeHtml(source.type)}</span></a>` +
      `${rowActions(["openSide", "copyPlace"], data, "source")}</div>`
    );
  };
  const cited = all.flatMap((source, at) => (source.cited ? [row(source, at)] : []));
  const read = all.flatMap((source, at) => (source.cited ? [] : [row(source, at)]));
  const counts = [`${cited.length} cited`, ...(read.length > 0 ? [`${read.length} read`] : [])];
  const others = read.length === 0
    ? ""
    : `<details class="read-list" data-turn="${index}"><summary>${read.length} read, not cited</summary>${read.join("")}</details>`;
  return (
    `<div class="sources"><div class="sources-head">Sources · ${counts.join(" · ")}</div>` +
    `${cited.join("")}${others}` +
    creditLines(all).map((line) => `<div class="dim credit">${escapeHtml(line)}</div>`).join("") +
    "</div>"
  );
}

/** The buttons under a turn, and the line of what its answer took. */
function actionsHtml(turn: Turn, index: number, last: boolean, busy: boolean): string {
  const cited = sourcesOf(turn).filter((source) => source.cited).length;
  const buttons = [
    ...(cited > 0
      ? [`<button class="action" data-action="openCited" data-turn="${index}">${openCitedLabel(cited)}</button>`]
      : []),
    ...(turn.html !== undefined
      ? [`<button class="action" data-action="copy" data-turn="${index}">Copy</button>`]
      : []),
    ...(last && !busy ? ['<button class="action" data-action="retry">/retry</button>'] : []),
  ];
  const footer = turn.footer === undefined ? "" : `<span class="footer">${escapeHtml(turn.footer)}</span>`;
  if (buttons.length === 0 && footer === "") {
    return "";
  }
  return `<div class="actions">${buttons.join("")}<span class="spacer"></span>${footer}</div>`;
}

/** Questions that fit any tree, for a person who does not know what to ask. */
export const EXAMPLES: readonly string[] = [
  "What does this tree do?",
  "Where does the program start?",
  "How do I run the tests?",
];

/**
 * What a new chat about *folder* reads. The words of the side are those of
 * `nextSideName`, with the same *mode* and *local*.
 */
export function readsLine(folder: string, mode: Mode, local: boolean | undefined): string {
  const here = `${folder} on ${THIS_MACHINE}`;
  const there = `the tree of ${THE_SERVER}`;
  const side = nextSideName(mode, local);
  const places = side === THIS_MACHINE ? here : side === THE_SERVER ? there : `${here} or ${there}`;
  return `An answer reads ${places}, and names its sources.`;
}

/**
 * The turns of a chat as HTML, oldest first. *busy* says an answer is on
 * its way. A chat with no turn says what it *reads*, and offers questions.
 */
export function turnsHtml(
  turns: readonly Turn[],
  busy = false,
  reads = "",
  asides: readonly Aside[] = [],
): string {
  if (turns.length === 0 && asides.length === 0) {
    const examples = EXAMPLES.map(
      (question) => `<button type="button" class="example" data-action="example">${question}</button>`,
    );
    return (
      `<div class="empty">${reads === "" ? "" : `<p class="reads">${escapeHtml(reads)}</p>`}` +
      `<div class="examples" role="group" aria-label="Example questions">${examples.join("")}</div>` +
      "<p>The chat reads a follow-up with the turns before it. Type / for the commands.</p></div>"
    );
  }
  const told = (after: number) =>
    asides.filter((aside) => aside.after === after).map(asideHtml).join("");
  const shown = turns
    .map((turn, index) => {
      const last = index === turns.length - 1;
      const question = `<div class="question">${escapeHtml(turn.question)}</div>`;
      if (turn.error !== undefined) {
        const kind = turn.stopped ? "error stopped" : "error";
        return `${question}<div class="${kind}">${escapeHtml(turn.error)}</div>${actionsHtml(turn, index, last, busy)}`;
      }
      if (turn.html === undefined) {
        // ish reports no step while an answer runs, so the line says
        // what an answer does, and turns until it is there.
        return `${question}<div class="waiting">${ICON_LOADING}<span>Searching, reading, and writing the answer</span></div>`;
      }
      const steps = turn.steps === undefined || turn.steps.length === 0
        ? ""
        : `<div class="steps">${ICON_CHECK}<span>${escapeHtml(stepsLine(turn.steps))}</span></div>`;
      const searched = searchedElse(turn)
        ? `<div class="searched">Searched for: ${escapeHtml(turn.searched.join(" | "))}</div>`
        : "";
      const note = turn.note === undefined
        ? ""
        : `<div class="searched">${escapeHtml(turn.note)}</div>`;
      const count = sourcesOf(turn).filter((source) => source.cited).length;
      return (
        `${question}${steps}${note}${searched}<div class="answer" data-turn="${index}">` +
        `${linkCitations(turn.html, count)}</div>${cardsHtml(turn, index)}` +
        `${actionsHtml(turn, index, last, busy)}${sourcesHtml(turn, index)}`
      );
    })
    .map((html, index) => html + told(index + 1));
  return told(0) + shown.join("");
}

/**
 * One `/about`: the line of the person, then the reply, or why there is
 * none. It marks no source, and the owner of a tree writes the text, so it
 * keeps no `data-` attribute.
 */
function asideHtml(aside: Aside): string {
  const line = `<div class="aside">${escapeHtml(aside.line)}</div>`;
  if (aside.error !== undefined) {
    return `${line}<div class="error">${escapeHtml(aside.error)}</div>`;
  }
  if (aside.html === undefined) {
    return `${line}<div class="waiting">${ICON_LOADING}<span>Counting what the tree holds</span></div>`;
  }
  const note = aside.note === undefined ? "" : `<div class="searched">${escapeHtml(aside.note)}</div>`;
  return `${line}${note}<div class="answer">${linkCitations(aside.html, 0)}</div>`;
}

/**
 * The chips above the text box: one for each filter, which a click on
 * its cross clears, a chip of the model `/model` chose, and the chip of
 * the side, which a click changes. The chip says `asks this machine`
 * or `asks the server`, so the side shows before a question goes.
 */
export function chipsHtml(
  filters: Filters,
  side: string,
  sideTitle: string,
  model?: string,
): string {
  const chip = (word: string, value: string) =>
    `<span class="fchip">${escapeHtml(`${word}:${value}`)}<a class="x" href="#" ` +
    `data-remove="${word}" data-value="${escapeHtml(value)}" ` +
    `aria-label="Clear ${escapeHtml(`${word}:${value}`)}">${ICON_CLOSE}</a></span>`;
  const chips = [
    ...filters.types.map((name) => chip("type", name)),
    ...filters.labels.map((name) => chip("label", name)),
    ...(filters.under ? [chip("under", filters.under)] : []),
    ...(model ? [chip("model", model)] : []),
  ];
  chips.push(
    `<a class="side" href="#" data-action="side" title="${escapeHtml(sideTitle)}">asks ${escapeHtml(side)}</a>`,
  );
  return chips.join("");
}

/** The most characters of a selection that "Ask ish about this" quotes. */
export const MAX_QUOTE = 2000;

/**
 * The start of a question about a selection: where it is, and the text
 * as a block of code. The person writes the question under it.
 */
export function quoteSelection(
  where: string,
  start: number,
  end: number,
  selected: string,
  language: string,
): string {
  const cut = selected.length > MAX_QUOTE ? `${selected.slice(0, MAX_QUOTE)}\n…` : selected;
  const fence = cut.includes("```") ? "~~~" : "```";
  const lines = start === end ? `${start}` : `${start}-${end}`;
  return `About ${where}:${lines}:\n${fence}${language}\n${cut.replace(/\n+$/, "")}\n${fence}\n\n`;
}

/**
 * The page of the view. Its script holds no chat: it shows the HTML the
 * extension sends, completes a command, and reports a question, a
 * click, and Stop. The policy allows the one script of *nonce* and
 * nothing from the network, so no text of an answer can run or load
 * anything. Every color is a color of the theme of VS Code.
 */
export function page(nonce: string): string {
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}';">
<style nonce="${nonce}">
  ${ACCENT_CSS}
  body { padding: 0; margin: 0; display: flex; flex-direction: column; height: 100vh;
    box-sizing: border-box; color: var(--vscode-foreground); font-family: var(--vscode-font-family);
    font-size: var(--vscode-font-size);
    --ish-line: var(--vscode-sideBarSectionHeader-border, var(--vscode-panel-border, rgba(128,128,128,.3)));
    --ish-edge: var(--vscode-contrastBorder, var(--vscode-widget-border, var(--ish-line)));
    --ish-chip: color-mix(in srgb, var(--vscode-foreground) 10%, transparent);
    --ish-tint: color-mix(in srgb, var(--ish-accent) 14%, transparent); }
  [hidden] { display: none !important; }
  .icon { width: 14px; height: 14px; flex: none; fill: none; stroke: currentColor; stroke-width: 1.5;
    stroke-linecap: round; stroke-linejoin: round; }
  .icon .solid { fill: currentColor; stroke: none; }
  .spin { animation: spin 1s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  @media (prefers-reduced-motion: reduce) { .spin { animation: none; } }
  .dim { color: var(--vscode-descriptionForeground); }
  .spacer { flex: 1; }
  #head { flex: none; display: flex; align-items: center; gap: 8px; padding: 8px 14px;
    border-bottom: 1px solid var(--ish-line); }
  #title { flex: 1; min-width: 0; font-weight: 600; font-size: 14px; white-space: nowrap; overflow: hidden;
    text-overflow: ellipsis; }
  #pill { flex: none; padding: 2px 10px; border-radius: 999px; font-size: 12px; font-weight: 500;
    color: var(--ish-accent); background: var(--ish-tint);
    border: 1px solid var(--vscode-contrastBorder, transparent); }
  #turns { flex: 1; overflow-y: auto; padding: 12px 14px; position: relative; }
  .question, .aside { align-self: flex-end; margin: 14px 0 8px auto; max-width: 88%; width: fit-content;
    padding: 6px 12px; border-radius: 12px 12px 3px 12px; line-height: 1.5; white-space: pre-wrap;
    background: var(--vscode-chat-requestBackground, var(--ish-chip));
    border: 1px solid var(--vscode-contrastBorder, transparent); }
  .waiting, .steps { display: flex; gap: 6px; align-items: center; font-size: 0.92em;
    color: var(--vscode-descriptionForeground); margin: 4px 0 8px; }
  .steps .icon { color: var(--vscode-testing-iconPassed, var(--vscode-charts-green)); }
  .answer { line-height: 1.6; }
  .answer table { border-collapse: collapse; }
  .answer th, .answer td { border: 1px solid var(--vscode-panel-border); padding: 2px 6px; }
  .answer pre { overflow-x: auto; }
  .answer code { font-family: var(--vscode-editor-font-family); }
  .answer :not(pre) > code { padding: 1px 4px; border-radius: 4px; background: var(--ish-chip); }
  .searched, .empty { color: var(--vscode-descriptionForeground); }
  .empty { line-height: 1.5; }
  .empty p { margin: 0 0 12px; }
  .empty .reads { color: var(--vscode-foreground); overflow-wrap: anywhere; }
  .examples { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; margin-bottom: 14px; }
  .example { max-width: 100%; padding: 5px 12px; border-radius: 7px; cursor: pointer; font: inherit; text-align: left;
    color: var(--vscode-foreground); background: transparent;
    border: 1px solid var(--vscode-contrastBorder, var(--vscode-widget-border, var(--vscode-panel-border))); }
  .example:hover { background: var(--vscode-toolbar-hoverBackground); }
  .example:focus-visible { outline: 1px solid var(--vscode-focusBorder); }
  .searched { font-size: 0.9em; margin-bottom: 4px; }
  .error { color: var(--vscode-errorForeground); margin-bottom: 6px; }
  .stopped { color: var(--vscode-descriptionForeground); }
  .chip { display: inline-flex; align-items: center; justify-content: center; min-width: 18px;
    height: 18px; padding: 0 4px; border-radius: 5px; box-sizing: border-box; font-size: 11px;
    font-weight: 700; vertical-align: 1px; text-decoration: none; border: 1px solid var(--vscode-contrastBorder, transparent);
    background: var(--ish-tint); color: var(--ish-accent); }
  .chip:hover, .chip:focus, .chip.on { background: var(--ish-accent); color: var(--ish-on); }
  .chip:hover, .chip:focus { outline: 1px solid var(--vscode-contrastActiveBorder, transparent); }
  .chip.blank { background: transparent; border-color: transparent; }
  #hover { position: absolute; left: 14px; right: 14px; z-index: 2; padding: 8px 10px;
    border-radius: 6px; background: var(--vscode-editorHoverWidget-background);
    color: var(--vscode-editorHoverWidget-foreground, var(--vscode-foreground));
    border: 1px solid var(--vscode-editorHoverWidget-border);
    box-shadow: 0 6px 18px var(--vscode-widget-shadow); }
  .card-head { display: flex; align-items: center; gap: 6px; font-size: 12px; }
  .card-name, .row-name { font-family: var(--vscode-editor-font-family); white-space: nowrap; }
  .card-name { font-weight: 600; }
  .card-text { margin: 6px 0 0; max-height: 14em; overflow: auto; white-space: pre-wrap;
    font-family: var(--vscode-editor-font-family); font-size: 0.92em; line-height: 1.55; }
  a.open { color: var(--vscode-textLink-foreground); text-decoration: none; }
  .actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 10px 0; font-size: 12px; }
  .action { padding: 4px 12px; border-radius: 7px; cursor: pointer; font: inherit; font-weight: 500;
    color: var(--vscode-foreground); background: transparent; border: 1px solid var(--ish-edge); }
  .action:hover { background: var(--vscode-toolbar-hoverBackground); }
  .action:focus-visible { outline: 1px solid var(--vscode-focusBorder); }
  .footer { color: var(--vscode-descriptionForeground); }
  .sources { border-top: 1px solid var(--ish-line); padding-top: 10px; margin-bottom: 8px; }
  .sources-head, .read-list summary { font-size: 11px; font-weight: 600; letter-spacing: 0.04em;
    text-transform: uppercase; color: var(--vscode-descriptionForeground); margin-bottom: 6px; }
  .credit { padding: 4px 6px; font-size: 11px; overflow-wrap: anywhere; }
  .read-list summary { cursor: pointer; margin: 6px 0 4px; }
  .row { display: flex; align-items: center; gap: 10px; height: 28px; padding: 0 10px 0 6px;
    border: 1px solid transparent; border-radius: 7px; color: inherit; text-decoration: none; font-size: 12px; }
  .source { position: relative; }
  .source:hover .row { background: var(--vscode-list-hoverBackground); }
  /* The buttons stay in the layout, because Tab gives no focus to a button with no display. */
  .source .row-actions { position: absolute; right: 7px; top: 5px; display: flex; opacity: 0; pointer-events: none; }
  .source:is(:hover, :has(:focus-visible)) .row-actions { opacity: 1; pointer-events: auto; }
  /* The buttons take the place of the type, so the name keeps its width. */
  .source:is(:hover, :has(:focus-visible)) .row { padding-right: 58px; }
  .source:is(:hover, :has(:focus-visible)) .row-type { display: none; }
  .row:focus-visible { outline: 1px solid var(--ish-accent); }
  .source .row.on { background: var(--ish-tint); border-color: color-mix(in srgb, var(--ish-accent) 50%, transparent); }
  body.vscode-high-contrast .row.on, body.vscode-high-contrast-light .row.on {
    background: transparent; border: 2px solid var(--vscode-contrastActiveBorder); }
  .row .chip { flex: none; min-width: 26px; }
  .row.read { opacity: 0.85; }
  .row-name { font-weight: 500; min-width: 0; max-width: 55%; overflow: hidden; text-overflow: ellipsis;
    flex: none; }
  .row-name.prose { font-family: var(--vscode-font-family); }
  /* The place is cut from the left, so its file and line stay in view. The
     marks keep the path in reading order inside the right-to-left box. */
  .row-where { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; flex: 1 1 0;
    direction: rtl; text-align: left; font-family: var(--vscode-editor-font-family); font-size: 11.5px; }
  .row-where::before, .row-where::after { content: "\\200E"; }
  .row .spacer { display: none; }
  .row-type { flex: none; font-size: 11px; }
  #bottom { flex: none; position: relative; padding: 10px 12px 8px; border-top: 1px solid var(--ish-line); }
  #slash { position: absolute; left: 12px; right: 12px; bottom: 100%; margin: 0 0 -6px; padding: 4px;
    border-radius: 6px; z-index: 3; background: var(--vscode-editorSuggestWidget-background);
    border: 1px solid var(--vscode-editorSuggestWidget-border);
    box-shadow: 0 6px 18px var(--vscode-widget-shadow); }
  .slash-row { display: flex; gap: 10px; padding: 4px 8px; border-radius: 4px; cursor: pointer;
    color: var(--vscode-editorSuggestWidget-foreground); }
  .slash-row.selected { background: var(--vscode-editorSuggestWidget-selectedBackground);
    color: var(--vscode-editorSuggestWidget-selectedForeground, inherit);
    outline: 1px solid var(--vscode-contrastActiveBorder, transparent); }
  .slash-cmd { font-family: var(--vscode-editor-font-family); min-width: 64px; flex: none;
    white-space: nowrap; }
  .slash-what { color: var(--vscode-descriptionForeground); }
  .slash-row.selected .slash-what { color: inherit; }
  #notice { font-size: 12px; color: var(--vscode-descriptionForeground); margin-bottom: 6px; }
  #notice:empty { display: none; }
  #chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; font-size: 11px; }
  .fchip { display: inline-flex; align-items: center; gap: 2px; padding: 1px 2px 1px 8px; border-radius: 6px;
    font-family: var(--vscode-editor-font-family); background: var(--ish-chip);
    border: 1px solid var(--vscode-contrastBorder, transparent); }
  .fchip .x { display: inline-flex; color: inherit; border-radius: 3px; }
  .fchip .x:hover { background: var(--vscode-toolbar-hoverBackground); }
  .side { padding: 1px 8px; border-radius: 999px; text-decoration: none; color: var(--vscode-descriptionForeground);
    border: 1px solid var(--ish-edge); }
  .side:hover { color: var(--vscode-foreground); }
  #ask { display: flex; align-items: flex-end; gap: 8px; padding: 6px 6px 6px 10px; border-radius: 8px;
    background: var(--vscode-input-background); border: 1px solid var(--vscode-input-border, var(--ish-edge)); }
  #ask:focus-within { border-color: var(--ish-accent);
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--ish-accent) 18%, transparent); }
  .prompt { align-self: flex-start; line-height: 28px; font-weight: 700; font-size: 15px; color: var(--ish-accent);
    font-family: var(--vscode-editor-font-family); }
  #question { flex: 1; min-height: 36px; resize: none; font: inherit; line-height: 1.5; border: none; outline: none;
    padding: 4px 0 0; color: var(--vscode-input-foreground); background: transparent; }
  #send { width: 30px; height: 30px; flex: none; display: flex; align-items: center; justify-content: center;
    border: 1px solid var(--vscode-contrastBorder, transparent); border-radius: 7px; cursor: pointer;
    color: var(--ish-on); background: var(--ish-accent); }
  #send:hover { filter: brightness(1.1); }
  #send:focus-visible { outline: 1px solid var(--vscode-focusBorder); outline-offset: 2px; }
  #large { width: 30px; height: 30px; flex: none; display: flex; align-items: center; justify-content: center;
    border: 1px solid var(--ish-edge); border-radius: 7px; cursor: pointer;
    color: var(--vscode-descriptionForeground); background: transparent; }
  #large:hover { background: var(--vscode-toolbar-hoverBackground); }
  #large:focus-visible { outline: 1px solid var(--vscode-focusBorder); outline-offset: 2px; }
  #large[aria-pressed="true"] { color: var(--ish-accent); border-color: var(--ish-accent); }
  /* While an answer runs, Enter in an empty field stops it, and asks nothing. */
  body:not(.ish-busy) .key[data-press="stop"], body.ish-busy .key[data-press="Enter"] { display: none; }
  body.ish-text .key[data-press="stop"]:not(.bare), body:not(.ish-text) .key.bare { display: none; }
  ${PARTS_CSS}
  ${VIM_CSS}
  body.ish-vim #mode { padding: 0 4px 4px; }
  /* The large field and the turns share the height that the small field leaves.
     Each starts at its small size and only grows, so the large field never
     overflows a view that holds the small one. The field gets about 40 % of a
     view of usual height. */
  body.ish-large #turns { flex: 4 1 0; }
  body.ish-large #bottom { flex: 3 0 auto; display: flex; flex-direction: column; }
  body.ish-large #ask { flex: 1 0 auto; }
  body.ish-large #question { align-self: stretch; }
  body.ish-large :is(#slash, #help) { box-sizing: border-box; max-height: 30vh; overflow-y: auto; }
</style>
</head>
<body>
<div id="stage">
<div id="head" hidden><span id="title"></span><span id="pill"></span></div>
<div id="turns"><div id="list"></div><div id="hover" hidden></div></div>
<div id="bottom">
  <div id="slash" role="listbox" aria-label="Commands" hidden></div>
  ${TOAST_HTML}
  <div id="notice" role="status"></div>
  <div id="chips"></div>
  ${MODE_HTML}
  <form id="ask">
    <span class="prompt" aria-hidden="true">❯</span>
    <textarea id="question" rows="2" placeholder="Ask about this tree, or type / for a command" aria-label="Question"></textarea>
    <button id="large" type="button" title="${LARGE_TITLE}" aria-label="${LARGE_TITLE}" aria-pressed="false">${ICON_LARGE}</button>
    <button id="send" type="submit" title="Ask" aria-label="Ask">${ICON_SEND}</button>
  </form>
</div>
${keyCard(CHAT_KEYS)}
</div>
${barsHtml(withBareStop(CHAT_BAR), {
    insert: withBareStop(CHAT_VIM_BAR.insert), normal: withBareStop(CHAT_VIM_BAR.normal),
  })}
<script nonce="${nonce}">
${editingScript()}
${PAGE_KEYS_SCRIPT}
${PARTS_SCRIPT}
</script>
<script nonce="${nonce}">
  ${escapeHtml.toString()}
  ${slashMatches.toString()}
  ${slashHtml.toString()}
  ${candidateHtml.toString()}
  const WORDS = ${JSON.stringify(KEYS)};
  ${lastWord.toString()}
  ${isFilterWord.toString()}
  ${takeCandidate.toString()}
  ${offerPlace.toString()}
  const SEND = ${JSON.stringify(ICON_SEND)};
  const STOP = ${JSON.stringify(ICON_STOP)};
  const WAIT = ${JSON.stringify(WAIT)};
  const NOT_EMPTY = ${JSON.stringify(NOT_EMPTY)};
  const KEEPS_TEXT = ${JSON.stringify(KEEPS_TEXT)};
  const EXAMPLES = ${JSON.stringify(EXAMPLES)};
  const vscode = acquireVsCodeApi();
  const turns = document.getElementById("turns");
  const list = document.getElementById("list");
  const hover = document.getElementById("hover");
  const question = document.getElementById("question");
  const send = document.getElementById("send");
  const large = document.getElementById("large");
  const slash = document.getElementById("slash");
  const help = document.getElementById("help");
  const notice = document.getElementById("notice");
  // Whether the notice tells the person to wait, until the reply is there.
  let held = false;
  const card = cardOf(help, question);
  // The answers whose list of the sources they only read is open, by turn.
  const unfolded = new Set();
  // The source opened last, as its turn and its number or its place in the sources.
  let opened = null;
  let busy = false;
  let editing = false;
  let commands = [];
  let matches = [];
  let selected = 0;
  let hideTimer;
  // The candidates of the filter word before the cursor, the text they are
  // for, and the space that goes between the two.
  let offered = null;
  // Whether the box has the keys of Vim.
  let vim = false;
  const inNormal = () => vim && document.body.dataset.ishMode === "normal";
  // Draw the cursor of the normal mode again, after the page wrote the box.
  function redraw() {
    if (vim) { ishField.refresh(question); }
  }

  // Show *html* in the list over the box, with its chosen row in view. A
  // large field leaves the list less room, so the list scrolls.
  function drawList(html) {
    slash.innerHTML = html;
    slash.querySelector(".selected")?.scrollIntoView({ block: "nearest" });
  }

  // The text before the cursor, which is what a filter word ends.
  function before() {
    // The block cursor of the normal mode stands on the last character.
    const at = inNormal() ? question.selectionEnd : question.selectionStart;
    return typeof at === "number" ? question.value.slice(0, at) : question.value;
  }
  // Show what follows the text of the field: the list over it, and the stop of the key bar.
  function showSlash() {
    document.body.classList.toggle("ish-text", question.value.trim() !== "");
    // The normal mode types no command, so it lists none.
    matches = inNormal() ? [] : slashMatches(question.value, commands);
    if (matches.length > 0) {
      offered = null;
      selected = Math.min(selected, matches.length - 1);
      drawList(slashHtml(matches, selected));
      slash.hidden = false;
    } else if (offered !== null) {
      selected = Math.min(selected, offered.candidates.length - 1);
      drawList(candidateHtml(offered.candidates, selected));
      slash.hidden = false;
    } else {
      selected = 0;
      slash.innerHTML = "";
      slash.hidden = true;
    }
  }
  function take(index) {
    const text = offered.text;
    const rest = question.value.slice(text.length);
    const next = takeCandidate(text + (offered.gap ?? ""), offered.candidates[index]);
    question.value = next + rest;
    offered = null;
    selected = 0;
    showSlash();
    question.focus();
    question.setSelectionRange(next.length, next.length);
    redraw();
  }
  function accept(index) {
    question.value = matches[index].cmd + " ";
    selected = 0;
    showSlash();
    question.focus();
    redraw();
  }
  // Show *line* over the field. The line takes height from the turns.
  function say(line) {
    const follow = atEnd();
    notice.textContent = line;
    if (follow) { turns.scrollTop = turns.scrollHeight; }
  }
  function stop() {
    vscode.postMessage({ type: "stop" });
  }
  function submit() {
    const text = question.value.trim();
    if (busy) {
      // An answer costs time and money, so a follow-up never ends one.
      if (text === "") { stop(); } else { held = true; say(WAIT); }
      return;
    }
    if (text === "") { return; }
    vscode.postMessage({ type: "ask", text, editing });
    editing = false;
    question.value = "";
    if (vim) {
      // \`u\` starts again, and \`J\` reads the sources of the next answer.
      ishField.sent(question);
      opened = null;
    }
    offered = null;
    showSlash();
  }
  document.getElementById("ask").addEventListener("submit", (event) => {
    event.preventDefault();
    // Only a press of the button gets here. While an answer runs, it is Stop.
    if (busy) { stop(); } else { submit(); }
  });
  // The extension holds the size, and answers with a message of type large.
  large.addEventListener("click", () => {
    vscode.postMessage({ type: "large" });
    question.focus();
  });
  question.addEventListener("input", () => { offered = null; selected = 0; showSlash(); });
  function onKey(event) {
    // F1 stops here, so VS Code does not open its command palette.
    if (event.key === "F1") {
      event.preventDefault();
      event.stopPropagation();
      card.show(!card.open);
      return;
    }
    // ctrl+g stops here too, so VS Code does not open Go to Line. The context
    // \`focusedView\` does not name this view while its page has the focus, so
    // no keybinding can take the key for this view alone.
    if (
      event.key.toLowerCase() === "g" && event.ctrlKey &&
      !event.shiftKey && !event.altKey && !event.metaKey
    ) {
      event.preventDefault();
      event.stopPropagation();
      vscode.postMessage({ type: "large" });
      return;
    }
    // The rules get a composed key too, because a dead key can be a motion.
    if (vim && vimKey(event)) { return; }
    // In the normal mode, the source that J marked has the two keys of a source.
    if (inNormal() && sourceKey(event, markedRow())) { return; }
    if (card.open && helpKey(event, false, help)) { return; }
    if (event.key === "Escape" && card.open) {
      event.preventDefault();
      card.show(false);
      return;
    }
    // A shortcut and its modifiers leave the card open.
    const beside = MODIFIERS.includes(event.key) || event.ctrlKey || event.altKey || event.metaKey;
    if (card.open && !beside) { card.show(false); }
    if (offered !== null && !slash.hidden) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const step = event.key === "ArrowDown" ? 1 : offered.candidates.length - 1;
        selected = (selected + step) % offered.candidates.length;
        drawList(candidateHtml(offered.candidates, selected));
        return;
      }
      if (event.key === "Tab" || (event.key === "Enter" && !event.shiftKey)) {
        event.preventDefault();
        take(selected);
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        offered = null;
        slash.hidden = true;
        return;
      }
    }
    if (
      event.key === "Tab" && slash.hidden && !event.shiftKey &&
      !event.ctrlKey && !event.altKey && !event.metaKey
    ) {
      // A word that is no filter word leaves Tab to the browser, so a
      // keyboard user can move on.
      const text = before();
      if (isFilterWord(text)) {
        event.preventDefault();
        vscode.postMessage({ type: "complete", text });
        return;
      }
    }
    if (matches.length > 0 && !slash.hidden) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const step = event.key === "ArrowDown" ? 1 : matches.length - 1;
        selected = (selected + step) % matches.length;
        drawList(slashHtml(matches, selected));
        return;
      }
      const whole = question.value.trim() === matches[selected].cmd;
      if (event.key === "Tab" || (event.key === "Enter" && !event.shiftKey && !whole)) {
        event.preventDefault();
        accept(selected);
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        slash.hidden = true;
        return;
      }
    }
    if (event.key === "Escape" && editing) {
      if (vim) { event.preventDefault(); }
      editing = false;
      question.value = "";
      showSlash();
      redraw();
      vscode.postMessage({ type: "cancelEdit" });
      return;
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  }
  question.addEventListener("keydown", (event) => {
    const normal = inNormal();
    onKey(event);
    // In the normal mode, a key the view takes runs no command of VS Code.
    if (normal && event.defaultPrevented) { event.stopPropagation(); }
  });
  // Run the key of *event* on the source of *row*, if both are there.
  // Return true for a key that this used.
  function sourceKey(event, row) {
    if (!row || !(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) { return false; }
    if (event.key === "Enter") {
      runSource("openSide", row);
    } else if (event.key === "y" && event.ctrlKey) {
      runSource("copyPlace", row);
    } else {
      return false;
    }
    event.preventDefault();
    event.stopPropagation();
    return true;
  }
  // The keys of the card, and of a source with the focus, from a place
  // beside the box. Return true for a key that this used.
  function besideKey(event) {
    if (event.key === "F1" || (event.key === "Escape" && card.open)) {
      card.show(!card.open);
    } else if (card.open && helpKey(event, false, help)) {
      return true;
    } else {
      return sourceKey(event, event.target.closest(".source")?.querySelector(".row"));
    }
    event.preventDefault();
    event.stopPropagation();
    return true;
  }
  // A click on an empty place leaves the focus on the page. The keys of
  // the normal mode still act there, and go to the box.
  document.addEventListener("keydown", (event) => {
    if (event.target === question || besideKey(event)) { return; }
    if (!inNormal() || !isFree(event)) { return; }
    const passed = fieldEvent(event, question);
    onKey(passed);
    if (passed.defaultPrevented) {
      event.stopPropagation();
      question.focus();
    }
  });
  slash.addEventListener("mousedown", (event) => {
    const row = event.target.closest(".slash-row");
    if (row === null) { return; }
    event.preventDefault();
    if (row.dataset.candidate !== undefined && offered !== null) {
      take(offered.candidates.indexOf(row.dataset.candidate));
      return;
    }
    accept(matches.findIndex((entry) => entry.cmd === row.dataset.cmd));
  });

  function showCard(chip) {
    const at = chip.closest("[data-turn]");
    const card = at === null ? null : document.getElementById("card-" + at.dataset.turn + "-" + chip.dataset.cite);
    if (card === null) { return; }
    clearTimeout(hideTimer);
    hover.innerHTML = card.innerHTML;
    hover.hidden = false;
    // The card shows under the paragraph of its chip, so it hides no line of it.
    const block = chip.closest("p, li, tr, blockquote, .answer > *") ?? chip;
    const box = block.getBoundingClientRect();
    const area = turns.getBoundingClientRect();
    hover.style.top = (box.bottom - area.top + turns.scrollTop + 4) + "px";
  }
  function hideCard() {
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => { hover.hidden = true; }, 250);
  }
  list.addEventListener("mouseover", (event) => {
    const chip = event.target.closest(".answer .chip[data-cite]");
    if (chip !== null) { showCard(chip); }
  });
  list.addEventListener("mouseout", (event) => {
    if (event.target.closest(".answer .chip[data-cite]") !== null) { hideCard(); }
  });
  list.addEventListener("focusin", (event) => {
    const chip = event.target.closest(".answer .chip[data-cite]");
    if (chip !== null) { showCard(chip); }
  });
  list.addEventListener("focusout", (event) => {
    if (event.target.closest(".answer .chip[data-cite]") !== null) { hideCard(); }
  });
  hover.addEventListener("mouseover", () => clearTimeout(hideTimer));
  hover.addEventListener("mouseout", hideCard);

  // Mark the row of the source opened last: the row clicked, or the row of
  // the number of a chip.
  function markOpened() {
    if (opened === null) { return; }
    for (const row of list.querySelectorAll(".row")) {
      const chip = row.firstElementChild;
      const same = row.dataset.turn === opened.turn && (opened.source !== undefined
        ? row.dataset.source === opened.source
        : chip !== null && chip.textContent === opened.n);
      row.classList.toggle("on", same);
    }
  }
  // The rows of the sources, by answer, oldest first.
  function answers() {
    const by = new Map();
    for (const row of list.querySelectorAll(".row")) {
      if (!by.has(row.dataset.turn)) { by.set(row.dataset.turn, []); }
      by.get(row.dataset.turn).push(row);
    }
    return [...by.values()];
  }
  function markedRow() {
    return Array.from(list.querySelectorAll(".row")).find((row) => row.classList.contains("on"));
  }
  // Run the button *action* of the source of *row*, which can be the button itself.
  function runSource(action, row) {
    const { turn, source } = row.dataset;
    vscode.postMessage({ type: action, turn: Number(turn), source: Number(source) });
    if (action === "openSide") {
      opened = { turn, source };
      markOpened();
    }
  }
  function selectSource(row) {
    opened = { turn: row.dataset.turn, source: row.dataset.source };
    markOpened();
    const folded = row.closest("details");
    if (folded !== null) { folded.open = true; }
    row.scrollIntoView({ block: "nearest" });
  }
  // The answer of the source selected last, else the last answer.
  function shownAnswer(all) {
    const at = opened === null ? -1 : all.findIndex((rows) => rows[0].dataset.turn === opened.turn);
    return at < 0 ? all.length - 1 : at;
  }
  const clamped = (index, count) => Math.max(0, Math.min(count - 1, index));
  function stepSource(step) {
    const all = answers();
    if (all.length === 0) { return; }
    const rows = all[shownAnswer(all)];
    const at = rows.indexOf(markedRow());
    selectSource(rows[at < 0 ? 0 : clamped(at + step, rows.length)]);
  }
  function stepAnswer(step) {
    const all = answers();
    if (all.length === 0) { return; }
    selectSource(all[clamped(shownAnswer(all) + step, all.length)][0]);
  }
  function openSelected() {
    const row = markedRow();
    if (row === undefined) { return; }
    vscode.postMessage({ type: "open", turn: Number(row.dataset.turn), source: Number(row.dataset.source) });
  }
  function copyLast() {
    const last = Array.from(list.querySelectorAll('[data-action="copy"]')).at(-1);
    if (last === undefined) {
      say("There is no answer yet. Ask a question first.");
      return;
    }
    vscode.postMessage({ type: "copy", turn: Number(last.dataset.turn) });
  }
  // The actions of the normal mode. The box keeps the focus.
  function act(action) {
    const step = action.includes("(") ? ishField.stepOf(action) : 0;
    if (action.startsWith("move(")) {
      if (offered !== null && !slash.hidden) {
        selected = wrapped(selected + step, offered.candidates.length);
      } else {
        turns.scrollBy(0, step * 40);
      }
    } else if (action.startsWith("page(")) {
      turns.scrollBy(0, step * turns.clientHeight / 2);
    } else if (action === "top") {
      turns.scrollTop = 0;
    } else if (action === "bottom") {
      turns.scrollTop = turns.scrollHeight;
    } else if (action.startsWith("aside(")) {
      stepSource(step);
    } else if (action.startsWith("file(")) {
      stepAnswer(step);
    } else if (action === "open") {
      openSelected();
    } else if (action === "copy") {
      copyLast();
    } else if (action === "keys") {
      card.show(!card.open);
    }
  }
  // Give a key to the normal mode first. Return true when it used the key,
  // or changed the mode with it.
  function vimKey(event) {
    if (card.open && helpKey(event, inNormal(), help)) { return true; }
    const was = inNormal();
    const used = ishField.key(event, card.open || !slash.hidden, act);
    if (!used && was === inNormal()) { return false; }
    event.preventDefault();
    event.stopPropagation();
    if (used && card.open && event.key !== "?") { card.show(false); }
    showSlash();
    return true;
  }
  // A press on a button of a source keeps the focus in the box.
  turns.addEventListener("mousedown", (event) => {
    if (event.target.closest(".row-action") !== null) { event.preventDefault(); }
  });
  turns.addEventListener("click", (event) => {
    const target = event.target.closest("[data-cite], [data-source], [data-action]");
    if (target === null) { return; }
    event.preventDefault();
    // A model writes the answer. In it, a chip of linkCitations opens its
    // source, and nothing else acts, whatever attributes it holds.
    const answer = target.closest(".answer");
    if (answer !== null) {
      if (target.matches("a.chip[data-cite]")) {
        vscode.postMessage({ type: "open", turn: Number(answer.dataset.turn || 0), n: Number(target.dataset.cite) });
        opened = { turn: answer.dataset.turn || "0", n: target.dataset.cite };
        markOpened();
      }
      return;
    }
    const at = target.dataset.turn ?? target.closest("[data-turn]")?.dataset.turn;
    const turn = Number(at || 0);
    if (target.dataset.action !== undefined && target.dataset.source !== undefined) {
      runSource(target.dataset.action, target);
    } else if (target.dataset.action === "example") {
      fillExample(target.textContent);
    } else if (target.dataset.action !== undefined) {
      vscode.postMessage({ type: target.dataset.action, turn });
    } else if (target.dataset.source !== undefined) {
      vscode.postMessage({ type: "open", turn, source: Number(target.dataset.source) });
      opened = { turn: String(turn), source: target.dataset.source };
      markOpened();
    } else {
      vscode.postMessage({ type: "open", turn, n: Number(target.dataset.cite) });
      opened = { turn: String(turn), n: target.dataset.cite };
      markOpened();
    }
  });
  // A fold sends its event to no element above it, so listen on the way down.
  list.addEventListener("toggle", (event) => {
    const { turn } = event.target.dataset;
    if (event.target.open) { unfolded.add(turn); } else { unfolded.delete(turn); }
  }, true);
  function unfold() {
    if (unfolded.size === 0) { return; }
    for (const fold of list.querySelectorAll(".read-list")) { fold.open = unfolded.has(fold.dataset.turn); }
  }
  // Put an example question in the field, for the person to change or send.
  function fillExample(text) {
    question.focus();
    if (question.value.trim() !== "" && !EXAMPLES.includes(question.value)) {
      say(KEEPS_TEXT);
      return;
    }
    question.value = text;
    question.setSelectionRange(text.length, text.length);
    redraw();
    closeList();
  }
  // List the commands, for an empty field or a command that a person types.
  function listCommands() {
    const text = question.value;
    if (text.trim() !== "" && !text.startsWith("/")) {
      say(NOT_EMPTY);
      return;
    }
    if (inNormal() || text.trim() === "") { question.value = "/"; }
    question.setSelectionRange(question.value.length, question.value.length);
    offered = null;
    selected = 0;
    showSlash();
  }
  // List the filter words, for a cursor that ends no filter word. The text changes only with a choice.
  function offerWords() {
    offered = { ...offerPlace(question.value, before().length), candidates: WORDS };
    selected = 0;
    showSlash();
  }
  function closeList() {
    offered = null;
    slash.hidden = true;
  }
  listenToBars(question, card, closeList, (keys) => {
    if (keys === "stop") {
      stop();
    } else if (keys === "commands") {
      listCommands();
    } else if (keys === "Tab" && slash.hidden && !isFilterWord(before())) {
      offerWords();
    } else {
      pressKeys(keys, question, onKey);
    }
  });
  document.getElementById("chips").addEventListener("click", (event) => {
    const target = event.target.closest("[data-remove], [data-action]");
    if (target === null) { return; }
    event.preventDefault();
    if (target.dataset.remove !== undefined) {
      vscode.postMessage({ type: "remove", filter: target.dataset.remove, value: target.dataset.value });
    } else {
      vscode.postMessage({ type: target.dataset.action });
    }
  });
  // Where the turns stand while they show a long reply from its question.
  let placed = null;
  // Whether the turns show their end, so that they keep to it as they change.
  function atEnd() {
    return turns.scrollTop !== placed && turns.scrollHeight - turns.scrollTop - turns.clientHeight < 40;
  }
  // Put the last question at the top, or the last line of an /about. Of one
  // taller than a third of the pane, show the end in that third, so the start
  // of the answer shows. The scroll stops at the end of the turns, so a short
  // reply shows whole.
  function showReply(line) {
    const asked = Array.from(list.querySelectorAll(":scope > " + line)).at(-1);
    if (asked === undefined) { return; }
    const end = asked.offsetTop + asked.offsetHeight;
    turns.scrollTop = Math.max(asked.offsetTop - 8, end - turns.clientHeight / 3);
    const below = turns.scrollHeight - turns.scrollTop - turns.clientHeight;
    placed = below > 1 ? turns.scrollTop : null;
  }
  window.addEventListener("message", (event) => {
    const data = event.data;
    if (data.type === "focus") {
      question.focus();
      return;
    }
    if (data.type === "toast") {
      showToast(data.text);
      return;
    }
    if (data.type === "large") {
      const follow = atEnd();
      document.body.classList.toggle("ish-large", data.large);
      if (follow) { turns.scrollTop = turns.scrollHeight; }
      large.setAttribute("aria-pressed", String(data.large));
      // A box does not scroll to its cursor when its size changes. A focus does.
      if (document.activeElement === question) {
        question.blur();
        question.focus();
      }
      return;
    }
    if (data.type === "keymap") {
      vim = data.keymap === "vim";
      document.body.classList.toggle("ish-vim", vim);
      if (vim) { ishField.refresh(question); } else { ishField.reset(question); }
      card.show(false);
      showSlash();
      return;
    }
    if (data.type === "fill") {
      question.value = data.text;
      editing = data.editing === true;
      offered = null;
      if (data.focus !== false) {
        question.focus();
        question.setSelectionRange(question.value.length, question.value.length);
      }
      redraw();
      showSlash();
      return;
    }
    if (data.type === "completed") {
      // Drop a reply for a text that changed since.
      const answer = data.completion;
      if (before() !== data.text || answer === undefined || answer === null) { return; }
      const rest = question.value.slice(data.text.length);
      const text = typeof answer.text === "string" ? answer.text : data.text;
      const candidates = Array.isArray(answer.candidates) ? answer.candidates.map(String) : [];
      if (text !== data.text) {
        question.value = text + rest;
        question.setSelectionRange(text.length, text.length);
        redraw();
        offered = null;
        selected = 0;
        showSlash();
        if (candidates.length > 1) {
          vscode.postMessage({ type: "complete", text });
        }
        return;
      }
      if (candidates.length > 1) {
        offered = { text, candidates };
        selected = 0;
        showSlash();
      }
      return;
    }
    if (data.type !== "turns") { return; }
    const follow = atEnd();
    // Another chat starts with no source opened, and with each list folded.
    if ((data.title ?? "") !== document.getElementById("title").textContent) {
      opened = null;
      unfolded.clear();
    }
    list.innerHTML = data.html;
    unfold();
    markOpened();
    hover.hidden = true;
    document.getElementById("title").textContent = data.title ?? "";
    document.getElementById("pill").textContent = data.side ?? "";
    document.getElementById("head").hidden = !data.title;
    if (document.body) {
      document.body.classList.toggle("remote", data.server === true);
      document.body.classList.toggle("ish-busy", data.busy === true);
    }
    document.getElementById("chips").innerHTML = data.chips ?? "";
    commands = data.commands ?? [];
    busy = data.busy === true;
    held = held && busy;
    notice.textContent = held ? WAIT : data.notice ?? "";
    send.innerHTML = busy ? STOP : SEND;
    send.title = busy ? "Stop" : "Ask";
    send.setAttribute("aria-label", send.title);
    // A person who scrolled away from the end stays there when a reply arrives.
    if (data.scroll === "reply" || data.scroll === "about") {
      if (follow) { showReply(data.scroll === "about" ? ".aside" : ".question"); }
    } else if (data.scroll === "turn") {
      showReply(".question");
    } else if (follow || data.scroll === "end") {
      turns.scrollTop = turns.scrollHeight;
    }
  });
  vscode.postMessage({ type: "ready" });
</script>
</body>
</html>`;
}
