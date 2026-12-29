// The side that Search and Chat read.
//
// The one place of the side is the setting `ish.source`. This module
// holds the words of each side, the choices of a menu, and the one rule
// that changes the side. It touches no editor, so each rule is tested
// alone.

import type { Mode } from "./source";

/** The key of a leftover side value of the chat in the workspace state. It is deleted at start. */
export const OLD_CHAT_SIDE = "ish.chat.side";

/** The words of a side, as every menu, title, and line says them. */
export const THIS_MACHINE = "this machine";
export const THE_SERVER = "the server";
export const BOTH_SIDES = "this machine and the server";

/** *words* with a capital first letter, for the start of a sentence or a label. */
export function sentence(words: string): string {
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** What a menu of the side offers: a choice, its words, and what it does. */
export interface SideChoice {
  mode: Mode;
  label: string;
  detail: string;
}

/** The choices of the side, in the order every menu lists them. */
export const SIDE_CHOICES: readonly SideChoice[] = [
  {
    mode: "auto",
    label: "$(arrow-swap) Automatic",
    detail:
      "This machine when the tree has an index, and the server when one is set. " +
      "A search reads both. A chat reads one.",
  },
  {
    mode: "local",
    label: "$(vm) This machine",
    detail: "The index of this tree",
  },
  {
    mode: "remote",
    label: "$(cloud) The server",
    detail: "The server that ISH_REMOTE or the user config names",
  },
];

/** The choices, with `current` on the description of the side now set. */
export function sideItems(now: Mode): Array<SideChoice & { description?: string }> {
  return SIDE_CHOICES.map((choice) =>
    choice.mode === now ? { ...choice, description: "current" } : { ...choice },
  );
}

/**
 * Change the side to *wanted*, the one way every menu and command does.
 * Write nothing when *wanted* is no choice or is the side now set.
 * Return true when the side changed.
 */
export async function changeSide(
  now: Mode,
  wanted: Mode | undefined,
  write: (mode: Mode) => PromiseLike<void>,
): Promise<boolean> {
  if (wanted === undefined || wanted === now) {
    return false;
  }
  await write(wanted);
  return true;
}

/**
 * The words that say where the next chat goes. *local* is true for this
 * machine, false for the server, and undefined while it is not known.
 * With no side known, the words follow the setting *mode*.
 */
export function nextSideName(mode: Mode, local: boolean | undefined): string {
  if (local !== undefined) {
    return local ? THIS_MACHINE : THE_SERVER;
  }
  if (mode === "local") {
    return THIS_MACHINE;
  }
  return mode === "remote" ? THE_SERVER : `${THIS_MACHINE} or ${THE_SERVER}`;
}

/** The state a workspace keeps, as much of it as this module reads. */
export interface Memory {
  get<T>(key: string): T | undefined;
  update(key: string, value: unknown): PromiseLike<void>;
}

/** Delete a leftover side value of the chat from the state. It is not copied to the setting. */
export function dropOldChatSide(state: Memory): PromiseLike<void> | undefined {
  return state.get(OLD_CHAT_SIDE) === undefined ? undefined : state.update(OLD_CHAT_SIDE, undefined);
}

/**
 * Tell a listener when the side setting changes. A change of the
 * settings that leaves the side as it was tells nobody.
 */
export class SideWatch {
  private last: Mode;

  constructor(
    private readonly read: () => Mode,
    private readonly changed: (mode: Mode) => void,
  ) {
    this.last = read();
  }

  /** Call it when any setting changes. */
  check(): void {
    const now = this.read();
    if (now !== this.last) {
      this.last = now;
      this.changed(now);
    }
  }
}

/**
 * Tell each listener of a change of the side. No listener waits for
 * another, and the failure of one stops no other.
 */
export async function tellEach(
  listeners: ReadonlyArray<() => PromiseLike<void> | undefined>,
  failed: (error: unknown) => void,
): Promise<void> {
  await Promise.all(
    listeners.map(async (listener) => {
      try {
        await listener();
      } catch (error) {
        failed(error);
      }
    }),
  );
}
