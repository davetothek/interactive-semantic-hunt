"""The command palette of the window: one field for every action, on ``ctrl+k``.

The palette lists the trees to open, the commands of the window, and
the searches run last. A word of the query finds an action when it
starts a word of its name, its detail, or its group. Case and accents do
not count. An action whose name holds each word comes before one that
holds a word in its detail alone. ``>`` before the query shows the
commands alone, and ``@`` the trees alone.

The palette runs nothing of its own. Each action calls the function
that the window already uses for it, so the palette and the control it
stands for can never do two different things.

The field is a combobox of the list, as the query of Search is. The
arrows, ``ctrl+n``, and ``ctrl+p`` move the mark, Enter runs the marked
action, and Esc closes the palette. The palette is a dialog, so the keys
of the view behind it do nothing while it is open.
"""

import html
import inspect
import re
import sys
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from nicegui import background_tasks, ui
from nicegui.events import GenericEventArguments

from ish.interfaces.gui.home import SETUP, Home, dialog_open, key_script, reveal

# The groups of the list, in the order they show.
TREES = "Open a tree"
COMMANDS = "Commands"
RECENT = "Recent searches"
GROUPS = (TREES, COMMANDS, RECENT)

# The first character of a query that keeps one group alone.
PREFIXES = {">": COMMANDS, "@": TREES}

# The global event that the key of the palette sends from the page.
OPEN_EVENT = "ish-palette"


def open_key(platform: str = sys.platform) -> str:
    """Return the key that opens the palette on *platform*.

    macOS keeps ``ctrl+k`` for the kill-line of its text fields, so the
    palette takes ``cmd+k`` there. The window and its browser run on the
    same machine, so the platform of the process is that of the page.
    """
    return "cmd+k" if platform == "darwin" else "ctrl+k"


def open_script(key: str) -> str:
    """Return the script that opens the palette on *key*, from anywhere in the page.

    The browser keeps the key for its own search field unless the page
    takes it, as ``key_script()`` does.
    """
    return key_script(key, OPEN_EVENT)


# The key that opens the palette here.
OPEN_KEY = open_key()

# What the lists of keys say of that key.
OPEN_HELP = "find a command, a tree, or a recent search"

# Bring the list back to its top, so the title of the first group shows.
TOP_SCRIPT = """
(() => {
  const box = getHtmlElement(ID);
  if (box) box.scrollTop = 0;
})();
"""

# The keys of the field that the browser decides on, as it alone knows
# the text at the moment of the key. The arrows, ``ctrl+n``, and
# ``ctrl+p`` move the mark, and keep the cursor where it is. Enter runs
# the marked action, and sends the text, so a fast typist runs the action
# of the text they see.
FIELD_KEYS_SCRIPT = """(event) => {
  if (event.isComposing || event.keyCode === 229) return;
  const ctrl = event.ctrlKey && !event.altKey && !event.metaKey && !event.shiftKey;
  const plain = !event.ctrlKey && !event.altKey && !event.metaKey && !event.shiftKey;
  let move = 0;
  if ((plain && event.key === "ArrowDown") || (ctrl && event.key === "n")) move = 1;
  if ((plain && event.key === "ArrowUp") || (ctrl && event.key === "p")) move = -1;
  if (move) {
    event.preventDefault();
    emit({move: move});
  } else if (plain && event.key === "Enter") {
    event.preventDefault();
    emit({run: true, text: event.target.value});
  }
}"""

# Tab and Shift+Tab go round the controls of the palette, so the focus
# stays in the dialog while it shows. Esc leaves it.
WRAP_SCRIPT = """(event) => {
  if (event.key !== "Tab") return;
  const box = event.currentTarget;
  const all = [...box.querySelectorAll("button, input, [tabindex]")]
    .filter((e) => e.tabIndex >= 0 && !e.disabled && e.offsetParent !== null);
  if (all.length === 0) return;
  const first = all[0], last = all[all.length - 1];
  if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  } else if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  }
}"""

# A word of a name or of a query: a run of letters, or a run of digits.
# ``v1.2.3`` holds the words ``v``, ``1``, ``2``, and ``3``, so ``1.2``
# finds it.
WORD = re.compile(r"[^\W\d_]+|\d+")

# The spans of a title that a query marks, and how many words of the
# query the title did not hold.
Hit = tuple[list[tuple[int, int]], int]


@dataclass(frozen=True, slots=True)
class Action:
    """One line of the palette, and the function of the window it runs.

    *run* may return a coroutine, which runs as a task of its own. Set
    *focus* when *run* gives the focus to a control of its own, so the
    palette gives no focus back as it closes. *words* are more words that
    find the action, which the line does not show. *code* shows the
    title in the font of code, as a query is. *server* marks an action of
    the server.
    """

    group: str
    title: str
    run: Callable[[], Any]
    icon: str
    detail: str = ""
    words: str = ""
    focus: bool = False
    code: bool = False
    server: bool = False


def split_query(text: str) -> tuple[str | None, str]:
    """Return the group that a prefix of *text* keeps, or None, and the rest."""
    text = text.lstrip()
    group = PREFIXES.get(text[:1])
    return group, text[1:] if group else text


def folded(text: str) -> tuple[str, list[int]]:
    """Return *text* with no case and no accent, and where each character comes from.

    Each character folds on its own, so a folded character always knows
    the character of *text* it comes from: ``ß`` folds to ``ss``, ``é``
    to ``e``, and ``İ`` to ``i``.
    """
    chars: list[str] = []
    at: list[int] = []
    for index, char in enumerate(text):
        bare = "".join(
            c
            for c in unicodedata.normalize("NFKD", char)
            if not unicodedata.combining(c)
        )
        for c in bare.casefold():
            chars.append(c)
            at.append(index)
    return "".join(chars), at


def marks_after(text: str, end: int) -> int:
    """Return *end* moved past each combining mark that follows it in *text*.

    A decomposed ``é`` is an ``e`` and a mark of its own. A bold end
    between them would split one letter in two.
    """
    while end < len(text) and unicodedata.combining(text[end]):
        end += 1
    return end


def matched(query: str, action: Action) -> Hit | None:
    """Return the spans of the title of *action* that *query* marks.

    Each word of *query* must start a word of the title, the detail, the
    group, or the more words of *action*. Case and accents do not count.
    A word that starts a word of the title marks that start, in the
    characters of the title. Also return how many words of *query* the
    title does not hold. Return None when a word of *query* finds nothing.
    """
    title, at = folded(action.title)
    starts = [(m.start(), m.group()) for m in WORD.finditer(title)]
    others = WORD.findall(folded(f"{action.detail} {action.group} {action.words}")[0])
    spans = []
    outside = 0
    for word in WORD.findall(folded(query)[0]):
        found = [
            (at[start], marks_after(action.title, at[start + len(word) - 1] + 1))
            for start, w in starts
            if w.startswith(word)
        ]
        if found:
            spans += found
        elif any(w.startswith(word) for w in others):
            outside += 1
        else:
            return None
    return spans, outside


def marked_html(text: str, spans: Sequence[tuple[int, int]]) -> str:
    """Return *text* as HTML, with each of *spans* in bold."""
    bold = [False] * len(text)
    for start, end in spans:
        for at in range(start, min(end, len(text))):
            bold[at] = True
    parts = []
    at = 0
    while at < len(text):
        end = at
        while end < len(text) and bold[end] == bold[at]:
            end += 1
        piece = html.escape(text[at:end], quote=True)
        parts.append(f"<b>{piece}</b>" if bold[at] else piece)
        at = end
    return "".join(parts)


def found(
    text: str, actions: Sequence[Action]
) -> list[tuple[Action, list[tuple[int, int]]]]:
    """Return each action that *text* finds, in the order of its group, with its spans.

    In a group, an action whose title holds more words of *text* comes
    first. Actions that hold as many keep the order the window gives:
    the tree open now first, and the search run last first.
    """
    only, query = split_query(text)
    hits = []
    for group in GROUPS:
        if only is not None and group != only:
            continue
        ranked = []
        for action in actions:
            if action.group != group:
                continue
            hit = matched(query, action)
            if hit is not None:
                ranked.append((hit[1], action, hit[0]))
        ranked.sort(key=lambda each: each[0])
        hits += [(action, spans) for _outside, action, spans in ranked]
    return hits


def row_html(action: Action, spans: Sequence[tuple[int, int]]) -> str:
    """Return the HTML of one line: its icon, title, and detail."""
    tile = (
        "ish-palette-icon ish-palette-server" if action.server else "ish-palette-icon"
    )
    title = "ish-palette-title"
    if action.code:
        title += " ish-palette-code"
    if action.group == TREES:
        title += " ish-palette-name"
    detail = (
        f'<span class="ish-palette-detail">{html.escape(action.detail)}</span>'
        if action.detail
        else ""
    )
    return (
        f'<span class="{tile}" aria-hidden="true">'
        f'<i class="material-icons">{html.escape(action.icon)}</i></span>'
        f'<span class="ish-palette-text"><span class="{title}">'
        f"{marked_html(action.title, spans)}</span>{detail}</span>"
        '<kbd class="ish-kbd ish-palette-enter" aria-hidden="true">Enter</kbd>'
    )


class Palette:
    """Show the actions of the window in one dialog, and run the one chosen."""

    def __init__(self, home: Home, actions: Callable[[], list[Action]]) -> None:
        self.home = home
        self._actions = actions
        # The actions of the window as the palette opened, and the ones
        # the query finds, in the order of the list.
        self.actions: list[Action] = []
        self.shown: list[Action] = []
        self.selected = -1
        self._rows: list[Any] = []
        # The text whose actions the list shows.
        self.text = ""

    def build(self) -> None:
        """Add the dialog of the palette to the page, and listen for its key."""
        ui.add_body_html(open_script(OPEN_KEY))
        ui.on(OPEN_EVENT, self.open)
        with (
            ui.dialog().props('aria-label="Commands"').mark("palette") as self.dialog,
            ui.card().classes("ish-palette") as card,
        ):
            card.on("keydown", js_handler=WRAP_SCRIPT)
            with ui.row().classes("w-full items-center no-wrap ish-palette-head"):
                ui.icon("chevron_right").classes("ish-muted text-xl")
                self.field = (
                    ui.input(
                        placeholder="Type a command or a tree",
                        on_change=lambda e: self.show(e.value or ""),
                    )
                    .props(
                        'borderless dense autofocus aria-label="Type a command or '
                        'a tree" role=combobox aria-autocomplete=list '
                        "aria-expanded=true"
                    )
                    .classes("grow ish-palette-field")
                    .mark("palette-field")
                )
                self.field.on("keydown", self._key, js_handler=FIELD_KEYS_SCRIPT)
                ui.button("Esc", on_click=self.dialog.close).props(
                    'flat dense no-caps aria-label="Close"'
                ).classes("ish-kbd ish-palette-close").mark("palette-close")
            # The field names the marked line, so the list takes no focus.
            # Chrome gives a box that scrolls a stop of Tab of its own.
            self.listing = (
                ui.column()
                .classes("w-full gap-0 ish-palette-list")
                .props('role=listbox aria-label="Actions" tabindex=-1')
                .mark("palette-list")
            )
            self.field.props(f"aria-controls={self.listing.html_id}")
            with ui.row().classes("w-full items-center no-wrap ish-palette-foot"):
                for cap in ("ctrl+n", "ctrl+p"):
                    ui.label(cap).classes("ish-kbd")
                ui.label("move")
                ui.label("Enter").classes("ish-kbd ml-3")
                ui.label("run")
                ui.space()
                ui.html(
                    "Type <b>&gt;</b> for commands only, <b>@</b> for trees"
                ).classes("ish-palette-hint")

    def open(self) -> None:
        """Show the palette with every action, unless a dialog or the setup shows."""
        if dialog_open(self.dialog.client) or self.home.tabs.value == SETUP:
            return
        self.actions = self._actions()
        self.dialog.props(remove="no-refocus")
        if self.field.value:
            self.field.set_value("")
        self.show("")
        self.dialog.open()

    def show(self, text: str) -> None:
        """List the actions that *text* finds, by group, and mark the first."""
        self.text = text
        hits = found(text, self.actions)
        self.shown = [action for action, _spans in hits]
        self._rows = []
        self.listing.clear()
        with self.listing:
            for group in GROUPS:
                members = [
                    (index, action, spans)
                    for index, (action, spans) in enumerate(hits)
                    if action.group == group
                ]
                if not members:
                    continue
                box = ui.column().classes("w-full gap-0").props("role=group")
                box._props["aria-label"] = group
                with box:
                    ui.label(group).classes("ish-caps ish-palette-group").props(
                        "aria-hidden=true"
                    )
                    for index, action, spans in members:
                        self._rows.append(self._row(index, action, spans))
            if not hits:
                ui.label("Nothing matches.").classes("ish-muted p-3").mark(
                    "palette-none"
                )
        self.selected = -1
        self.field.props(remove="aria-activedescendant")
        if self.shown:
            self.select(0)

    def _row(self, index: int, action: Action, spans: list[tuple[int, int]]) -> Any:
        """Add the line of *action* at *index*: one element, an option."""
        return (
            ui.html(row_html(action, spans), sanitize=False)
            .classes("ish-palette-row")
            .props("role=option aria-selected=false")
            .on("click", lambda: self.run(index))
            .mark("palette-row")
        )

    def select(self, index: int) -> None:
        """Mark the line at *index*, and name it to a screen reader."""
        if not 0 <= index < len(self._rows):
            return
        if 0 <= self.selected < len(self._rows):
            before = self._rows[self.selected]
            before.classes(remove="ish-selected")
            before.props("aria-selected=false")
        self.selected = index
        row = self._rows[index]
        row.classes(add="ish-selected")
        row.props("aria-selected=true")
        self.field.props(f"aria-activedescendant={row.html_id}")
        if index == 0:
            # The first line shows with the title of its group above it.
            row.client.run_javascript(TOP_SCRIPT.replace("ID", str(self.listing.id)))
        else:
            reveal(row)

    def move(self, delta: int) -> None:
        """Move the mark by *delta*, and stop at the first and the last line."""
        if self._rows:
            self.select(max(0, min(len(self._rows) - 1, self.selected + delta)))

    def _key(self, event: GenericEventArguments) -> None:
        """Act on a key of the field that the browser decided on."""
        key = dict(event.args)
        if "move" in key:
            self.move(int(key["move"]))
        elif key.get("run"):
            text = str(key.get("text", self.text))
            if text != self.text:
                self.show(text)
            self.run(self.selected)

    def run(self, index: int) -> None:
        """Close the palette, and run the action at *index*."""
        if not 0 <= index < len(self.shown):
            return
        action = self.shown[index]
        if action.focus:
            # The action gives the focus to a control of its own.
            self.dialog.props(add="no-refocus")
        self.dialog.close()
        # Each action runs in the slot of the page, as a click on its own
        # control does. A coroutine runs as a task, whose slot stack starts
        # empty, so it enters the slot itself.
        layout = self.dialog.client.layout
        with layout:
            done = action.run()
        if inspect.iscoroutine(done):
            background_tasks.create(_within(layout, done))


async def _within(layout: Any, done: Any) -> None:
    """Run the coroutine *done* in the slot of *layout*."""
    with layout:
        await done
