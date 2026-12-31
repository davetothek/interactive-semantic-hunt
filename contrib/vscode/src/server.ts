// One resident ish-mcp process per workspace folder.
//
// Spawning ish for every keystroke pays interpreter and library startup
// each time, about half a second. A resident server pays it once and
// answers in about a tenth of that. Starting is idempotent: the server
// is spawned on first use and reused after, so nothing runs until
// something asks a question.

import { spawn, type ChildProcess } from "node:child_process";

import { LineBuffer, notification, Pending, request } from "./rpc";

/** The protocol revision this client asks for. The server echoes it. */
export const PROTOCOL_VERSION = "2025-06-18";

/** How long a call may wait before it is given up. A cold model can
 * take seconds to load, so this is generous. */
export const CALL_TIMEOUT_MS = 60_000;

export interface ServerOptions {
  /** The command that starts the server, `ish-mcp` by default. */
  command: string;
  args?: string[];
  /** The tree the server is started in. It reads its config there. */
  cwd: string;
  /** Where the server's stderr goes, one line at a time. */
  log?: (line: string) => void;
  /** Called when the process goes away, with the reason. */
  onStopped?: (reason: string) => void;
  timeoutMs?: number;
  /**
   * Whether a call names the tree, true by default. A server searches
   * its own tree, so `ish remote mcp` ignores a path and adds a note.
   */
  paths?: boolean;
  /**
   * Told the `keymap` that the handshake of each process gives in its
   * `_meta`, or undefined for an ish that gives none.
   */
  onKeymap?: (keymap: unknown) => void;
}

/** What `index_status` reports, as far as a status bar needs it. */
export interface IndexState {
  /** What the refresh is doing, or undefined when nothing runs. */
  refreshing?: string;
  chunks?: number;
  /** Why a search leaves an index of the tree out, or undefined when none is. */
  leftOut?: string;
  /** Why the last refresh of the tree failed, or undefined when none did. */
  problem?: string;
}

/** What `complete_filter` answers. */
export interface Completion {
  text: string;
  candidates: string[];
}

/**
 * What `search_code` answers: one line for each result, each result as
 * data when the server sends it, and the text of a partial answer when
 * the tree has no index and the sources beside it answered.
 *
 * The lines come from `_meta.results`, and the data from
 * `_meta.entries`. A server older than `_meta.results`, and
 * `ish remote mcp` with results, send no `_meta.results`, so the lines of
 * the text that look like a result stand in. Only a local server of a
 * newer ish sends `_meta.entries`. A server of an older ish, and
 * `ish remote mcp`, send no note.
 */
export interface Found {
  lines: string[];
  /** Each result as data, from `_meta.entries`, when the server sends them. */
  entries?: unknown[];
  note?: string;
  /** Why nothing matched, from `_meta.nothing`. An older ish sends none. */
  nothing?: Nothing;
  /** True while the query ends in a filter word half typed, from `_meta.typing`. */
  typing?: true;
}

/** Why a search found nothing, and what helps, which is "" when nothing does. */
export interface Nothing {
  text: string;
  step: string;
}

/** Read `_meta.nothing`, or give undefined for another shape. */
function parseNothing(sent: unknown): Nothing | undefined {
  const { text, step } = (sent ?? {}) as { text?: unknown; step?: unknown };
  return typeof text === "string" && text !== ""
    ? { text, step: typeof step === "string" ? step : "" }
    : undefined;
}

interface ToolResult {
  content?: Array<{ type: string; text?: string }>;
  isError?: boolean;
  _meta?: { note?: unknown; results?: unknown; entries?: unknown; [key: string]: unknown };
}

/**
 * One command of a chat, as the `commands` of the `chats` listing gives
 * it: the name, what it takes, empty for nothing, and what it does.
 */
export interface ChatCommand {
  name: string;
  argument: string;
  description: string;
}

/** The text of a tool result, and the `_meta` beside it when the server sent one. */
export interface ToolReply {
  text: string;
  meta?: Record<string, unknown>;
}

/**
 * How many server processes this extension host started, over every
 * `IshServer`. A restart of the servers makes new objects, so a count of
 * one object would start again at 1, and a chat could take a new
 * process for the one that held its model.
 */
let processes = 0;

export class IshServer {
  private child: ChildProcess | undefined;
  /** The number of the process that runs, or ran last, over every server. */
  private started = 0;
  private readonly pending = new Pending();
  /** The last line the process wrote on stderr, to say why it stopped. */
  lastError = "";
  /** The commands of a chat that the process `process` gave, once asked. */
  private listed: { process: number; commands: Promise<ChatCommand[] | undefined> } | undefined;

  constructor(private readonly options: ServerOptions) {}

  /** Whether a process is up. */
  get running(): boolean {
    return this.child !== undefined;
  }

  /**
   * Start the server unless it is already running.
   *
   * A command that cannot start reports through the `error` event,
   * which arrives after this returns. The call that asked then fails
   * with the reason, so nothing waits for an answer that never comes.
   */
  ensure(): void {
    if (this.child !== undefined) {
      return;
    }
    const child = spawn(this.options.command, this.options.args ?? [], {
      cwd: this.options.cwd,
      stdio: ["pipe", "pipe", "pipe"],
      // On POSIX the server leads a process group of its own, so `stop()`
      // reaches each process it started, such as claude for an answer.
      // On Windows a detached process opens a console window, and
      // `stop()` ends the tree with taskkill instead.
      detached: process.platform !== "win32",
    });
    this.child = child;
    this.started = ++processes;

    // Each process has a buffer of its own, so a line that a stopped
    // process left half written never joins the first line of the next.
    const lines = new LineBuffer();
    child.stdout?.setEncoding("utf8");
    child.stdout?.on("data", (chunk: string) => {
      if (this.child !== child) {
        return;
      }
      for (const line of lines.push(chunk)) {
        this.pending.settle(line);
      }
    });
    child.stderr?.setEncoding("utf8");
    const errors = new LineBuffer();
    child.stderr?.on("data", (chunk: string) => {
      for (const line of errors.push(chunk)) {
        this.options.log?.(line);
        if (line.trim() !== "") {
          // Drop the time and the level that the log of ish starts with.
          this.lastError = line.trim().replace(/^.*?\[[A-Z]+\]\s*/, "");
        }
      }
    });
    // A process can go before it reads a request. The write then fails here,
    // and an error that nobody hears ends up with the editor. The end of the
    // process gives the reason and fails the calls.
    child.stdin?.on("error", (error: Error) => this.options.log?.(`cannot write to the server: ${error.message}`));
    child.on("error", (error: Error) => {
      this.gone(child, `cannot start ${this.options.command}: ${error.message}`);
    });
    child.on("exit", (code) => {
      this.gone(
        child,
        code === null || code === 0
          ? "the server stopped"
          : `the server stopped with code ${code}`,
      );
    });

    // Say hello. The server answers every call whether or not the
    // handshake is done, so nothing waits on it.
    void this.call("initialize", {
      protocolVersion: PROTOCOL_VERSION,
      capabilities: {},
      clientInfo: { name: "ish-vscode" },
    })
      .then((result) => {
        if (this.child === child) {
          const meta = (result as { _meta?: { keymap?: unknown } } | undefined)?._meta;
          this.options.onKeymap?.(meta?.keymap);
          this.write(notification("notifications/initialized"));
        }
      })
      .catch(() => undefined);
  }

  /**
   * Stop the server and each process it started. Starting again is a
   * call to `ensure()`.
   *
   * ish stops the model of the answer under way on SIGTERM. The signal
   * goes to the whole group too, so a model it started stops even when
   * the server cannot stop it.
   */
  stop(): void {
    const child = this.child;
    if (child === undefined) {
      return;
    }
    this.child = undefined;
    stopTree(child);
    this.pending.failAll("the server was stopped");
  }

  /**
   * Which process of this server runs: its number over every server of
   * the extension host, or -1 while none runs. A server holds the chats
   * it answers in memory alone, so a client that set something in a
   * chat sets it again when the value moves. It moves as a process goes,
   * by a stop or a crash, so a call after it knows before it starts the
   * next process, and no two processes share a number.
   */
  get starts(): number {
    return this.child === undefined ? -1 : this.started;
  }

  /** Send one request and return its result. */
  call(method: string, params?: unknown): Promise<unknown> {
    this.ensure();
    const { id, promise } = this.pending.open(
      this.options.timeoutMs ?? CALL_TIMEOUT_MS,
    );
    if (!this.write(request(id, method, params))) {
      // Nothing will answer, so let the caller stop waiting now.
      this.pending.failAll("the server has gone");
    }
    return promise;
  }

  /** Call one tool and return its text. A tool failure rejects. */
  async callTool(
    name: string,
    args: Record<string, unknown>,
  ): Promise<string> {
    return (await this.toolResult(name, args)).text;
  }

  /**
   * Call one tool and return its text, and its `_meta` when the server
   * sent one. A tool failure rejects.
   */
  async callToolReply(name: string, args: Record<string, unknown>): Promise<ToolReply> {
    const { text, result } = await this.toolResult(name, args);
    const meta = result._meta;
    return typeof meta === "object" && meta !== null && !Array.isArray(meta)
      ? { text, meta }
      : { text };
  }

  /** Call one tool and return its text and its result. A tool failure rejects. */
  private async toolResult(
    name: string,
    args: Record<string, unknown>,
  ): Promise<{ text: string; result: ToolResult }> {
    const result = (await this.call("tools/call", {
      name,
      arguments: args,
    })) as ToolResult;
    const text = result.content?.[0]?.text ?? "";
    if (result.isError) {
      throw new Error(text || `${name} failed`);
    }
    return { text, result };
  }

  /** The arguments of a call, with the tree only where the server takes one. */
  private located(args: Record<string, unknown>, path: string): Record<string, unknown> {
    return this.options.paths === false ? args : { ...args, path };
  }

  /**
   * Resolve true once the server answers, and false when it stops first.
   * `ish remote mcp` stops at once when no server is set, and says why
   * in `lastError`.
   */
  async available(): Promise<boolean> {
    try {
      await this.call("initialize", {
        protocolVersion: PROTOCOL_VERSION,
        capabilities: {},
        clientInfo: { name: "ish-vscode" },
      });
      return true;
    } catch {
      return false;
    }
  }

  /** Whether a stored index reaches *path*. Asking starts no index. */
  async exists(path: string): Promise<boolean> {
    const text = await this.callTool("index_exists", this.located({}, path));
    const parsed = JSON.parse(text) as { exists?: unknown };
    return parsed.exists === true;
  }

  /**
   * Ask for ranked results, one line each, in the plain shape, with the
   * note of a partial answer from `_meta`. A tree that reaches no index
   * fails the call, and the error holds the text.
   */
  async search(
    query: string,
    path: string,
    limit: number,
  ): Promise<Found> {
    const { text, result } = await this.toolResult(
      "search_code",
      this.located({ query, limit, format: "plain" }, path),
    );
    const results = result._meta?.results;
    const found: Found = {
      lines: Array.isArray(results)
        ? results.filter((entry): entry is string => typeof entry === "string")
        : // "No results for ..." and the note are prose, not results.
          text.split("\n").filter((line) => line.startsWith("[")),
    };
    const entries = result._meta?.entries;
    if (Array.isArray(entries)) {
      found.entries = entries;
    }
    const note = result._meta?.note;
    if (typeof note === "string" && note !== "") {
      found.note = note;
    }
    const nothing = parseNothing(result._meta?.nothing);
    if (nothing !== undefined) {
      found.nothing = nothing;
    }
    if (result._meta?.typing === true) {
      found.typing = true;
    }
    return found;
  }

  /**
   * The commands of a chat, from the `chats` listing of the tree at
   * *path*. Ask once for each process, so a new process of a newer ish
   * gives its own list. Resolve undefined when the listing has no
   * `commands`, as from an ish of 0.21.0 or older, and when the call
   * fails, so the client shows its own list. A command that cannot
   * start, such as an empty one, fails too.
   */
  chatCommands(path: string): Promise<ChatCommand[] | undefined> {
    try {
      this.ensure();
    } catch {
      return Promise.resolve(undefined);
    }
    if (this.listed?.process !== this.started) {
      this.listed = {
        process: this.started,
        commands: this.callTool("chats", this.located({}, path)).then(
          parseCommands,
          () => undefined,
        ),
      };
    }
    return this.listed.commands;
  }

  /** Ask the ish daemon, through the server, for a refresh. Return at once. */
  async refresh(path: string): Promise<void> {
    await this.callTool("refresh_index", this.located({}, path));
  }

  /** Report what the index holds, and whether a refresh is running. */
  async status(path: string): Promise<IndexState> {
    const text = await this.callTool("index_status", this.located({}, path));
    return parseStatus(text);
  }

  /** Finish the filter word *query* ends in. */
  async complete(query: string, path: string): Promise<Completion> {
    const text = await this.callTool("complete_filter", this.located({ query }, path));
    const parsed = JSON.parse(text) as Partial<Completion>;
    return {
      text: typeof parsed.text === "string" ? parsed.text : query,
      candidates: Array.isArray(parsed.candidates) ? parsed.candidates : [],
    };
  }

  private write(text: string): boolean {
    const stdin = this.child?.stdin;
    if (stdin === undefined || stdin === null || stdin.destroyed) {
      return false;
    }
    try {
      stdin.write(text);
      return true;
    } catch {
      return false;
    }
  }

  /**
   * Fail the calls of *child*, which went away. A process that `stop()`
   * ended is no longer the child, and the end of it touches nothing of
   * the process that started after it.
   */
  private gone(child: ChildProcess, reason: string): void {
    if (this.child !== child) {
      return;
    }
    this.child = undefined;
    this.pending.failAll(reason);
    this.options.onStopped?.(reason);
  }
}

/**
 * End *child* and each process it started: its process group on POSIX,
 * and its tree with taskkill on Windows. Fall back to the child alone.
 */
export function stopTree(child: ChildProcess): void {
  const pid = child.pid;
  if (pid === undefined) {
    child.kill();
    return;
  }
  if (process.platform === "win32") {
    spawn("taskkill", ["/pid", String(pid), "/T", "/F"], { stdio: "ignore" }).on(
      "error",
      () => child.kill(),
    );
    return;
  }
  try {
    process.kill(-pid, "SIGTERM");
  } catch {
    child.kill();
  }
}

/** Read the lines that a status bar and the Search view need out of `index_status`. */
export function parseStatus(text: string): IndexState {
  const state: IndexState = {};
  const doing = /refreshing\s*:\s*([^\n]+)/.exec(text)?.[1]?.trim();
  if (doing !== undefined && doing !== "no") {
    state.refreshing = doing;
  }
  const chunks = /chunks\s*:\s*(\d+)/.exec(text)?.[1];
  if (chunks !== undefined) {
    state.chunks = Number(chunks);
  }
  const leftOut = /left out\s*:\s*([^\n]+)/.exec(text)?.[1]?.trim();
  if (leftOut !== undefined) {
    state.leftOut = leftOut;
  }
  const problems = [...text.matchAll(/^ *problem *: *(\S.*)$/gm)].map((match) => match[1].trim());
  if (problems.length > 0) {
    state.problem = problems.join(" ");
  }
  return state;
}

/**
 * Read the `commands` of a `chats` listing, in their order. Resolve
 * undefined for a reply with no list. Leave out an entry whose name is
 * no command, as a command starts with a slash.
 */
export function parseCommands(text: string): ChatCommand[] | undefined {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return undefined;
  }
  const commands = (parsed as { commands?: unknown } | null)?.commands;
  if (!Array.isArray(commands)) {
    return undefined;
  }
  const words = (value: unknown) => (typeof value === "string" ? value : "");
  return commands
    .filter((entry): entry is Record<string, unknown> => typeof entry === "object" && entry !== null)
    .map((entry) => ({
      name: words(entry.name),
      argument: words(entry.argument),
      description: words(entry.description),
    }))
    .filter((entry) => entry.name.startsWith("/"));
}
