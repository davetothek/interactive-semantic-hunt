// The file that a result of the server opens.
//
// A path of the server names no file of this machine. `ish remote mcp`
// reads the file from the server, writes a private copy, and gives its
// path with the lines of the result in it. ish decides what the copy
// holds, as for the window and the Neovim client. The module touches no
// editor, so each rule is tested alone.

import { Latest } from "./find";
import { pageOf, type Result, type Where } from "./results";

/** The copy of the source of one result, and the lines of the result in it. */
export interface Copy {
  file: string;
  first: number;
  last: number;
  /** Why the copy holds the result alone, or an empty text. */
  note: string;
  /** The web page that is the original. It opens, and the copy is for a preview. */
  page?: string;
}

/** A result of a search, or a source of an answer, as much as an open reads. */
export type Source = Pick<Result, "path" | "symbol" | "page"> & Where;

/** What calls the tools of the server, as much as this module uses. */
export interface ToolCaller {
  callTool(name: string, args: Record<string, unknown>): Promise<string>;
}

/** What a person reads when ish on this machine has no `open_source` tool. */
export const TOO_OLD =
  "this ish cannot open a source of the server. Update ish on this machine";

/** What a person reads when the server gives no line of a page or a slide. */
export const NO_LINES =
  "the server gives no lines of this source. Update ish on the server and on this machine";

/** Read the reply of `open_source`. Throw for a reply that names no file. */
export function copyOfReply(text: string): Copy {
  let read: Record<string, unknown> | null = null;
  try {
    read = JSON.parse(text) as Record<string, unknown> | null;
  } catch {
    // A text that is no JSON names no file.
  }
  if (typeof read?.file !== "string" || read.file === "") {
    throw new Error("the answer names no file");
  }
  const line = (value: unknown, least: number): number =>
    typeof value === "number" && value >= least ? Math.floor(value) : least;
  const first = line(read.first, 1);
  const page = pageOf(read.page);
  return {
    file: read.file,
    first,
    last: line(read.last, first),
    note: typeof read.note === "string" ? read.note : "",
    ...(page === undefined ? {} : { page }),
  };
}

export class ServerSources {
  private readonly looks = new Latest();
  /** The preview under way. It never rejects. */
  private flight: Promise<unknown> = Promise.resolve();

  /** *server* gives the process that reads the sources for a tree. */
  constructor(private readonly server: (root: string) => ToolCaller) {}

  /**
   * Get the copy of *source* for a preview. One preview reads at a time,
   * and only the newest one waits for it, so a run down the list reads few
   * files. Resolve undefined when a newer call took its place.
   */
  async look(root: string, source: Source, query: string): Promise<Copy | undefined> {
    const current = this.looks.next();
    await this.flight;
    if (!current()) {
      return undefined;
    }
    const call = this.read(root, source, query);
    this.flight = call.catch(() => undefined);
    const copy = await call;
    return current() ? copy : undefined;
  }

  /** Get the copy of *source* to open it now. A preview that waits is dropped. */
  want(root: string, source: Source, query: string): Promise<Copy> {
    this.looks.drop();
    return this.read(root, source, query);
  }

  private async read(root: string, source: Source, query: string): Promise<Copy> {
    const line = source.startLine ?? source.lines?.[0];
    if (line === undefined) {
      throw new Error(NO_LINES);
    }
    const args: Record<string, unknown> = {
      file: source.path,
      line,
      last: source.endLine ?? source.lines?.[1] ?? line,
    };
    if (source.symbol !== "" && source.symbol !== "<anonymous>") {
      args.symbol = source.symbol;
    }
    if (query.trim() !== "") {
      args.query = query.trim();
    }
    let text: string;
    try {
      text = await this.server(root).callTool("open_source", args);
    } catch (error) {
      const why = error instanceof Error ? error.message : String(error);
      throw new Error(why.includes("Unknown tool") ? TOO_OLD : why);
    }
    return copyOfReply(text);
  }
}
