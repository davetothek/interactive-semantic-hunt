// The keymap of the text fields of the views: `standard`, or `vim`.
//
// The setting `ish.keymap` wins. Under `auto`, a view takes `keymap` of
// the ish config of the folder that it reads. A server of ish that runs
// in that folder gives the value in its handshake.

/** What the setting `ish.keymap` holds. */
export type KeymapSetting = "auto" | "standard" | "vim";

export type KeymapName = "standard" | "vim";

/** A view with a text field. */
export interface KeymapView {
  /** The folder that the view reads. */
  folder(): string | undefined;
  setKeymap(name: KeymapName): void;
}

export class Keymap {
  /** The keymap of each folder, as its servers gave it last. */
  private readonly told = new Map<string, KeymapName>();
  /** The keymap of the config that each view took last. */
  private readonly learned = new Map<KeymapView, KeymapName>();
  /** The keymap that each view has. */
  private readonly used = new Map<KeymapView, KeymapName>();

  constructor(
    private readonly setting: () => KeymapSetting,
    private readonly views: ReadonlyArray<KeymapView>,
  ) {}

  /**
   * Take the value that a server of *folder* gave. A server of an older
   * ish gives none, which changes nothing.
   */
  tell(folder: string, value: unknown): void {
    if (value === "vim" || value === "standard") {
      this.told.set(folder, value);
      this.check();
    }
  }

  /**
   * Give each view its keymap, when it changed. A view whose folder no
   * server told of keeps the value of the config that it has.
   */
  check(): void {
    const set = this.setting();
    for (const view of this.views) {
      const folder = view.folder();
      const told = folder === undefined ? undefined : this.told.get(folder);
      const learned = told ?? this.learned.get(view) ?? "standard";
      this.learned.set(view, learned);
      const name = set === "vim" || set === "standard" ? set : learned;
      if (name !== (this.used.get(view) ?? "standard")) {
        this.used.set(view, name);
        view.setKeymap(name);
      }
    }
  }
}
