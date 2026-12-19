// The chat of the Chat view: what the server replies, and what the view shows.
//
// The `chat` tool of `ish-mcp` answers one turn in a call, and a call
// with the id of the chat is a follow-up. This module reads a reply and
// builds the page. It knows nothing of the editor, so it needs no
// window to test.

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
  /**
   * A file of this machine that holds the text a server sent, which
   * opens in place of the page of the server. A browser does not hold
   * the token that page asks for.
   */
  copy?: string;
  /** The first line of the source, when it has lines. */
  line?: number;
  /** The last line of the source, when it has lines. */
  end?: number;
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
  cited: Cited[];
  searched: string[];
  /** Why the turn has no answer, when it has none. */
  error?: string;
  /** A word on how the turn was asked, such as that the chat started again. */
  note?: string;
}

/** The types and labels that narrow each question of the view. */
export interface Filters {
  types: string[];
  labels: string[];
}

/** One chat of the view: its tree, its side, and its turns. */
export interface Conversation {
  root: string;
  /** Whether it reads the tree on this machine, and not a server. */
  local: boolean;
  turns: Turn[];
  /** The id of the chat on the server, once the first reply gave it. */
  chat?: string;
  /** The name of the server it asks, once a reply gave it. */
  host?: string;
  /** When it started, in milliseconds. */
  started: number;
}

/** Where a new chat asks: as the search does, this tree, or the server. */
export type Side = "auto" | "local" | "remote";

/**
 * Say where the next question goes. A chat in view names its own tree
 * or server. With no chat, name what the person chose for a new one, so
 * a change of the side shows before the first question.
 */
export function placeLine(
  chat: Pick<Conversation, "local" | "host"> | undefined,
  folder: string,
  wanted: Side,
): string {
  if (chat !== undefined) {
    if (chat.local) {
      return `this tree: ${folder}`;
    }
    return chat.host === undefined ? "the server" : `the server ${chat.host}`;
  }
  if (wanted === "local") {
    return "a new chat asks this tree";
  }
  if (wanted === "remote") {
    return "a new chat asks the server";
  }
  return "a new chat asks this tree, or the server when the tree has no index";
}

/** How many chats the view keeps, which is how many the server keeps. */
export const MAX_KEPT = 16;

/** One chat that ish kept on this machine, as the `chats` tool lists it. */
export interface Kept {
  chat: string;
  title: string;
  questions: number;
  updated: number;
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
export function filterArgs(filters: Filters): Record<string, string[]> {
  const args: Record<string, string[]> = {};
  if (filters.types.length > 0) {
    args.type = [...filters.types];
  }
  if (filters.labels.length > 0) {
    args.label = [...filters.labels];
  }
  return args;
}

/** The filters as the words a query takes, or nothing with no filter. */
export function filtersLine(filters: Filters): string {
  return [
    ...filters.types.map((name) => `type:${name}`),
    ...filters.labels.map((name) => `label:${name}`),
  ].join(" ");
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

/** Where a source of a chat opens. */
export type Target =
  | { kind: "file"; file: string; line?: number; end?: number }
  | { kind: "none"; reason: string };

/** What a person reads when a source of a server sent no text. */
export const NO_TEXT = "The server sent no text of this source, so there is nothing to open.";

/**
 * Return where *cited* opens: a file of this tree at its lines, or the
 * copy of the text a server sent. A source of a server never opens its
 * page, which asks a browser for a token it does not hold.
 */
export function targetOf(
  cited: Cited,
  local: boolean,
  resolve: (relative: string) => string,
): Target {
  if (local) {
    return { kind: "file", file: resolve(cited.path), line: cited.line, end: cited.end };
  }
  if (cited.copy !== undefined) {
    return { kind: "file", file: cited.copy };
  }
  return { kind: "none", reason: NO_TEXT };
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
  if (typeof entry.copy === "string" && entry.copy !== "") {
    cited.copy = entry.copy;
  }
  const location = entry.location as Record<string, unknown> | null | undefined;
  if (
    location?.kind === "lines" &&
    typeof location.start === "number" &&
    typeof location.end === "number"
  ) {
    cited.line = location.start;
    cited.end = location.end;
  }
  return cited;
}

/**
 * Read the reply of the `chat` tool. Throw for text that is not a reply,
 * so a server that writes badly reads as an error and not as an answer.
 */
export function parseReply(reply: string): ChatReply {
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
  return read;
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
  const lines = cited.end === undefined || cited.end === cited.line
    ? `${cited.line}`
    : `${cited.line}-${cited.end}`;
  return `${cited.path}:${lines}`;
}

/** Whether a search ran for other words than the question itself. */
export function searchedElse(turn: Pick<Turn, "question" | "searched">): boolean {
  return turn.searched.some((query) => query.trim() !== turn.question.trim());
}

export function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/**
 * Make each `[n]` marker of *html* a link to source *n*, for the markers
 * up to *count*. Leave the tags, and the text of code, as they are.
 */
export function linkCitations(html: string, count: number): string {
  let code = 0;
  return html
    .split(/(<[^>]*>)/)
    .map((piece) => {
      if (piece.startsWith("<")) {
        if (/^<(pre|code)\b/i.test(piece)) {
          code++;
        } else if (/^<\/(pre|code)\b/i.test(piece)) {
          code = Math.max(0, code - 1);
        }
        return piece;
      }
      if (code > 0) {
        return piece;
      }
      return piece.replace(/\[(\d+)\]/g, (marker, digits: string) => {
        const n = Number(digits);
        return n >= 1 && n <= count
          ? `<a class="cite" href="#" data-cite="${n}">${marker}</a>`
          : marker;
      });
    })
    .join("");
}

/** The sources of one turn, as a list a click opens. */
function sourcesHtml(turn: Turn, index: number): string {
  if (turn.cited.length === 0) {
    return "";
  }
  const items = turn.cited
    .map((cited) => {
      const label = escapeHtml(sourceLabel(cited));
      const symbol = cited.symbol === "" || cited.symbol === sourceLabel(cited)
        ? ""
        : ` <span class="symbol">${escapeHtml(cited.symbol)}</span>`;
      return (
        `<li value="${cited.n}"><a class="source" href="#" data-turn="${index}" ` +
        `data-cite="${cited.n}">${label}</a>${symbol}</li>`
      );
    })
    .join("");
  return `<ol class="sources">${items}</ol>`;
}

/** The turns of a chat as HTML, oldest first. */
export function turnsHtml(turns: readonly Turn[]): string {
  if (turns.length === 0) {
    return '<p class="empty">Ask a question about this tree. A follow-up is read in the light of the chat.</p>';
  }
  return turns
    .map((turn, index) => {
      const question = `<div class="question">${escapeHtml(turn.question)}</div>`;
      if (turn.error !== undefined) {
        return `${question}<div class="error">${escapeHtml(turn.error)}</div>`;
      }
      if (turn.html === undefined) {
        return `${question}<div class="waiting">Searching and writing the answer</div>`;
      }
      const searched = searchedElse(turn)
        ? `<div class="searched">Searched for: ${escapeHtml(turn.searched.join(" | "))}</div>`
        : "";
      const note = turn.note === undefined
        ? ""
        : `<div class="searched">${escapeHtml(turn.note)}</div>`;
      return (
        `${question}${note}${searched}<div class="answer" data-turn="${index}">` +
        `${linkCitations(turn.html, turn.cited.length)}</div>${sourcesHtml(turn, index)}`
      );
    })
    .join("");
}

/**
 * The page of the view. Its script holds no chat: it shows the HTML the
 * extension sends, and reports a question, a click on a source, and a
 * new chat. The policy allows the one script of *nonce* and nothing from
 * the network, so no text of an answer can run or load anything.
 */
export function page(nonce: string): string {
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}';">
<style nonce="${nonce}">
  body { padding: 0 8px; display: flex; flex-direction: column; height: 100vh; box-sizing: border-box; }
  #turns { flex: 1; overflow-y: auto; padding: 8px 0; }
  .question { font-weight: 600; margin: 12px 0 4px; padding: 6px 8px;
    background: var(--vscode-editor-inactiveSelectionBackground); border-radius: 4px; }
  .answer table { border-collapse: collapse; }
  .answer th, .answer td { border: 1px solid var(--vscode-panel-border); padding: 2px 6px; }
  .answer pre { overflow-x: auto; }
  .searched, .empty, .symbol { color: var(--vscode-descriptionForeground); }
  .searched { font-size: 0.9em; margin-bottom: 4px; }
  .error { color: var(--vscode-errorForeground); }
  .waiting { color: var(--vscode-descriptionForeground); font-style: italic; }
  .waiting::after { content: "..."; }
  .sources { margin: 4px 0 0; padding-left: 2em; font-size: 0.9em; }
  .cite { text-decoration: none; }
  #scope { color: var(--vscode-descriptionForeground); font-size: 0.9em; padding-top: 4px; }
  #scope:empty { display: none; }
  #ask { display: flex; gap: 4px; padding: 8px 0; }
  #question { flex: 1; resize: none; font: inherit; color: var(--vscode-input-foreground);
    background: var(--vscode-input-background); border: 1px solid var(--vscode-input-border, transparent);
    padding: 4px 6px; }
  button { color: var(--vscode-button-foreground); background: var(--vscode-button-background);
    border: none; padding: 4px 10px; cursor: pointer; }
  button:disabled { opacity: 0.5; cursor: default; }
</style>
</head>
<body>
<div id="turns"></div>
<div id="scope"></div>
<form id="ask">
  <textarea id="question" rows="2" placeholder="Ask about this tree"></textarea>
  <button id="send" type="submit">Ask</button>
</form>
<script nonce="${nonce}">
  const vscode = acquireVsCodeApi();
  const turns = document.getElementById("turns");
  const question = document.getElementById("question");
  const send = document.getElementById("send");
  function submit() {
    const text = question.value.trim();
    if (text === "" || send.disabled) { return; }
    vscode.postMessage({ type: "ask", text });
    question.value = "";
  }
  document.getElementById("ask").addEventListener("submit", (event) => {
    event.preventDefault();
    submit();
  });
  question.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  });
  turns.addEventListener("click", (event) => {
    const link = event.target.closest("a[data-cite]");
    if (link === null) { return; }
    event.preventDefault();
    const answer = link.closest("[data-turn]");
    vscode.postMessage({
      type: "open",
      turn: Number((link.dataset.turn ?? answer?.dataset.turn) || 0),
      n: Number(link.dataset.cite),
    });
  });
  window.addEventListener("message", (event) => {
    if (event.data.type === "draft") {
      question.value = event.data.text;
      question.focus();
      question.setSelectionRange(question.value.length, question.value.length);
      return;
    }
    if (event.data.type !== "turns") { return; }
    turns.innerHTML = event.data.html;
    document.getElementById("scope").textContent = event.data.scope ?? "";
    send.disabled = event.data.busy;
    turns.scrollTop = turns.scrollHeight;
  });
  vscode.postMessage({ type: "ready" });
</script>
</body>
</html>`;
}
