"""The Search view of the window: a query, its results by file, and a preview.

A search runs on one daemon thread, as in the TUI, with a generation
stamp on each query, so a keystroke never waits behind a query nobody
wants.

The query field holds the filters as chips and the words as text. A
filter word turns into a chip when a space follows it at the cursor. The
browser lifts the word out of the field, so a fast typist loses no
letter to a round trip. The results group by file, as the picker of the
terminal groups them, and the types of the results show as facets with
a count each. The keys of the picker move through the results, while
the query field keeps the keys it needs.
"""

import asyncio
import html
import json
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nicegui import background_tasks, ui
from nicegui.events import GenericEventArguments, KeyEventArguments

from ish.application.filters import FILTER_KEYS, Filters, parse_query, refused
from ish.domain.match import Match
from ish.interfaces.format import credit_lines, display_path, symbol_of
from ish.interfaces.gui.home import (
    OPEN_IN_EDITOR,
    OPEN_PAGE,
    TRY_AGAIN,
    Home,
    dialog_open,
    labelled,
)
from ish.interfaces.gui.keys import COPY_KEY, Entry, Rows, always, tip
from ish.interfaces.gui.offer import IndexOffer
from ish.interfaces.gui.palette import OPEN_HELP, OPEN_KEY
from ish.interfaces.gui.theme import CODE_PANE
from ish.interfaces.nothing import (
    EMPTY_INDEX,
    Nothing,
    kept_values,
    to_search,
    why_empty,
)
from ish.interfaces.places import find, listed, needs_login, short_path
from ish.interfaces.python.session import joined
from ish.interfaces.results import asks_about, group_by_file, kind_label, lines_of
from ish.interfaces.vocabulary import (
    A_SERVER,
    ASK_KEYS_WINDOW,
    BAR_LABELS,
    HELP_LABELS,
    SEARCH_PLACEHOLDER,
    SHARED,
    HelpGroup,
    Shared,
    counted,
    name_of_server,
    nothing_to_ask,
    sentence,
    side_words,
)
from ish.interfaces.worker import DaemonWorker

log = logging.getLogger("ish.gui")

# A filter word, as ``type:code``: a key of ``filters.py`` and a value.
_KEYS = "|".join(FILTER_KEYS)
FILTER_WORD = re.compile(rf"(?<!\S)((?:{_KEYS}):\S+)")

# The keys of the query that the browser decides on, as it alone knows
# the cursor and the text at the moment of the key. It sends a small
# dict, and the view acts on it:
# - a space after a filter word at the cursor lifts the word out of the
#   field, and sends it before the field changes, so the chip and the
#   rest arrive in order and a fast typist loses no letter;
# - Tab finishes a filter word whose key the person wrote, as ``type:co``.
#   A word with no ``:`` keeps Tab for the focus, and so does a filter
#   word with nothing to finish. Shift+Tab always moves the focus back;
# - alt+p shows or hides the preview, by the physical key, as macOS
#   writes another letter for it;
# - Backspace in an empty field drops the last chip.
# A key that an input method composes is left alone.
QUERY_KEYS_SCRIPT = """(event) => {
  if (event.isComposing || event.keyCode === 229) return;
  const field = event.target;
  const at = field.selectionStart;
  const before = field.value.slice(0, at);
  if (event.altKey && event.code === "KeyP") {
    event.preventDefault();
    emit({preview: true});
    return;
  }
  if (event.ctrlKey || event.altKey || event.metaKey) return;
  if (event.key === "Backspace") {
    if (field.value === "") emit({drop: true});
    return;
  }
  if (event.key === "Tab") {
    if (event.shiftKey) return;
    const word = before.match(/(?:^|\\s)(\\S+)$/);
    if (word && KEY_LIST.some((k) => word[1].startsWith(k + ":"))) {
      event.preventDefault();
      emit({complete: true});
    }
    return;
  }
  if (event.key !== " " || at !== field.selectionEnd) return;
  const found = before.match(/(^|\\s)((?:KEYS):\\S+)$/);
  if (!found) return;
  event.preventDefault();
  const left = before.slice(0, found.index + found[1].length);
  let right = field.value.slice(at);
  if (left === "" || left.endsWith(" ")) right = right.replace(/^ +/, "");
  field.value = left + right;
  field.setSelectionRange(left.length, left.length);
  emit({lift: found[2]});
  field.dispatchEvent(new Event("input", {bubbles: true}));
}""".replace("KEY_LIST", json.dumps(list(FILTER_KEYS))).replace("KEYS", _KEYS)

# What shows for filters alone while the views read a server.
WORDS_FIRST = Nothing(
    "The server lists nothing for a filter alone.", "Type a word to search for."
)

# How many queries the window remembers, newest first.
RECENT_QUERIES = 8

# The label of each built-in type in a facet. Another type shows its name.
FACET_LABELS = {"code": "Code", "test": "Tests", "doc": "Docs", "config": "Config"}

# The key of each shared action, as the bar names it.
SHARED_KEYS = {
    Shared.OPEN: "Enter",
    Shared.COPY: COPY_KEY,
    Shared.ASK: ASK_KEYS_WINDOW,
    Shared.COMPLETE: "Tab",
    Shared.KEYS: "F1",
}

# Every key of the view, as the card lists it.
KEYS: dict[HelpGroup, Rows] = {
    HelpGroup.QUERY: (
        (("/",), "go to the query"),
        ((ASK_KEYS_WINDOW,), HELP_LABELS[Shared.ASK]),
        (("Tab",), HELP_LABELS[Shared.COMPLETE]),
        (("Esc",), "leave the query"),
    ),
    HelpGroup.RESULTS: (
        (("Enter", "o"), HELP_LABELS[Shared.OPEN]),
        ((COPY_KEY, "y"), HELP_LABELS[Shared.COPY]),
        (("↓", "↑"), "move the mark, also from the query"),
        (("ctrl+n", "ctrl+p"), "move the mark, also from the query"),
        (("j", "k"), "move the mark"),
        (("click",), "mark a result, and show it in the preview"),
        (("double click",), "open it, as Enter does"),
    ),
    HelpGroup.PREVIEW: (
        (("v",), "read the whole file in the window"),
        (("alt+p",), "show or hide the preview"),
    ),
}

# What each button of the preview says on hover, and its keys.
COPY_TIP = (sentence(HELP_LABELS[Shared.COPY]), f"{COPY_KEY}, y")
READ_TIP = ("Read the whole file in the window", "v")
OPEN_TIP = ("Open the source in the editor", "Enter, o")
OPEN_PAGE_TIP = ("Open the page in the browser", "Enter, o")

# What the bar says when a click on ``complete`` finds nothing to finish.
NO_FILTER = "Start a filter word first, such as type:co. Then Tab finishes it."

# How long a click on the marked result waits for a second one.
DOUBLE_CLICK_MS = 250

# What a click on a result does, as the browser counts the clicks. One click
# marks the result. One click on the marked result reads its file, once no
# second click comes. A double click opens it, as Enter does.
ROW_SCRIPT = """(event) => {
  clearTimeout(window.ishRead);
  if (event.detail === 2) emit({open: true});
  if (event.detail > 1) return;
  if (!event.currentTarget.classList.contains("ish-selected")) emit({mark: true});
  else window.ishRead = setTimeout(() => emit({read: true}), DELAY);
}""".replace("DELAY", str(DOUBLE_CLICK_MS))

# A key outside a field that the page takes from the browser: ``/``
# opens no find bar while the Search view shows, and an arrow in the list
# moves the mark and scrolls nothing. Tab keeps moving the focus, so the
# keyboard reaches every control.
KEYS_SCRIPT = """
<script>
// Remember whether the focus was last in the list of results. A new
// search redraws the list, and the focus falls to the page with no event,
// so the next mark takes it back. See REVEAL_SCRIPT.
document.addEventListener("focusin", (event) => {
  window.ishListFocus = !!event.target.closest(".ish-results");
}, true);
document.addEventListener("keydown", (event) => {
  const focus = document.activeElement;
  const tag = focus ? focus.tagName : "";
  if (["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(tag)) return;
  const view = document.querySelector(".ish-search-view");
  if (!view || !view.offsetParent) return;
  const inList = !!(focus && focus.closest && focus.closest(".ish-results"));
  const arrow = event.key === "ArrowDown" || event.key === "ArrowUp";
  if (event.key === "/" || (arrow && inList)) event.preventDefault();
}, true);
</script>
"""

# Keep the marked row in view, as a picker of the terminal does. Scroll
# the list alone, so the query and the facets stay where they are. A
# row that goes up keeps the line of its heading in view too. While the
# focus is in the list, it moves with the mark. A new search that
# redraws the list while it holds the focus gives the focus to its mark.
REVEAL_SCRIPT = """
(() => {
  const row = getHtmlElement(ID);
  const box = row && row.closest(".ish-results");
  if (!box) return;
  const focus = document.activeElement;
  const fell = (!focus || focus === document.body) && window.ishListFocus;
  if (focus !== row && (fell || box.contains(focus))) row.focus({preventScroll: true});
  const r = row.getBoundingClientRect(), b = box.getBoundingClientRect();
  if (r.top < b.top) box.scrollTop += r.top - b.top - 32;
  else if (r.bottom > b.bottom) box.scrollTop += r.bottom - b.bottom + 4;
})();
"""

# Move the focus to the control after the query, as Tab does. A filter
# word with nothing to finish gives Tab back to the focus.
NEXT_CONTROL_SCRIPT = """
(() => {
  const field = document.activeElement;
  const all = [...document.querySelectorAll(
    "a[href], button, input, select, textarea, [tabindex]")]
    .filter((e) => e.tabIndex >= 0 && !e.disabled && e.offsetParent !== null);
  const next = all[all.indexOf(field) + 1];
  if (next) next.focus();
})();
"""

# What the preview says while no result is marked.
NOTHING_MARKED = (
    '<p class="ish-muted ish-hint">Type to search, or pick a search you ran '
    "before. Press F1 for the keys.</p>"
)


def lift_filters(text: str) -> tuple[list[str], str]:
    """Return each filter word of *text*, and the words of *text* without them."""
    return FILTER_WORD.findall(text), " ".join(FILTER_WORD.sub(" ", text).split())


def facets(kinds: Sequence[str]) -> list[tuple[str, int]]:
    """Return each type of *kinds* with its count: the built-in ones first."""
    counts: dict[str, int] = {}
    for kind in kinds:
        counts[kind] = counts.get(kind, 0) + 1
    order = [*FACET_LABELS, *sorted(set(counts) - set(FACET_LABELS))]
    return [(kind, counts[kind]) for kind in order if kind in counts]


def facet_label(kind: str) -> str:
    """Return the label of the facet of type *kind*."""
    return FACET_LABELS.get(kind, kind.capitalize())


@dataclass(frozen=True, slots=True)
class Found:
    """What a search of *query* gave: the results, how many, and their types.

    *why* says why there are none, and *beside* is what to show beside the results.
    *missing* is the text of a tree with no index, which no search reads.
    """

    query: str
    results: list[Match]
    total: int = 0
    kinds: list[str] = field(default_factory=list)
    why: Nothing = Nothing("")
    beside: str | None = None
    missing: str = ""


def _escaped(text: str) -> str:
    return html.escape(text, quote=True)


def row_html(kind: str, name: str, lines: str, score: float | None) -> str:
    """Return the HTML of one result: its kind, name, lines, and score bar."""
    bar = ""
    if score is not None:
        fill = round(max(0.0, min(1.0, score)) * 100)
        bar = (
            f'<span class="ish-score" role="img" aria-label="Score {score:.2f}" '
            f'style="--ish-fill: {fill}%"></span>'
        )
    return (
        f'<span class="ish-kind">{_escaped(kind)}</span>'
        f'<span class="ish-sym">{_escaped(name)}</span>'
        f'<span class="ish-lines">{_escaped(lines)}</span>{bar}'
    )


def heading_html(shown: Path, count: int) -> str:
    """Return the HTML of the heading of a file: its folder, name, and count."""
    folder = "" if str(shown.parent) == "." else f"{shown.parent}/"
    matches = "1 match" if count == 1 else f"{count} matches"
    return (
        '<i class="material-icons ish-file-icon" aria-hidden="true">description</i>'
        f'<span class="ish-folder">{_escaped(folder)}</span>'
        f'<span class="ish-file">{_escaped(shown.name)}</span>'
        f'<span class="ish-count">{matches}</span>'
    )


class SearchView:
    """Search the side the window reads, and preview the marked result."""

    def __init__(self, home: Home, *, debounce: float) -> None:
        self.home = home
        self.debounce = debounce
        self._searcher = DaemonWorker("ish-gui-search")
        # Which query is the current one. A thread asks, because a
        # query handed to it cannot be called back.
        self._generation = 0
        self.results: list[Match] = []
        # The type of each result, for the facets.
        self.kinds: list[str] = []
        # The type the facets show, or every type when empty.
        self.facet = ""
        # The index of each result shown, in the order of the list.
        self.order: list[int] = []
        self.selected = -1
        self._rows: dict[int, Any] = {}
        # The filter words of the query, shown as chips.
        self.words: list[str] = []
        # The whole query of the results shown, for the hits of the preview.
        self._shown_query = ""
        self.preview_shown = True
        self.empty_shown = False
        # The query that the list answers, or None while it answers none. A
        # half-typed filter keeps that answer.
        self._answered: str | None = None
        # Each value that a filter of the tree takes, by the key of the filter.
        self._names: dict[str, Sequence[str]] = {}
        # What an open tree with no index shows in place of results.
        self.offer = IndexOffer(home, "search")
        # The chips the field shows, which a Backspace removes from the end.
        self._drawn: list[tuple[str, str]] = []
        # The time of the last search, and the total it found.
        self._took = 0
        self._total = 0

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def build(self) -> None:
        """Add the widgets of the view to the page."""
        ui.add_body_html(KEYS_SCRIPT)
        self.keys = ui.keyboard(on_key=self.on_key).mark("keys")
        with ui.column().classes("w-full h-full gap-0 no-wrap ish-search-view"):
            with ui.row().classes("w-full items-center no-wrap ish-search-head"):
                self._build_query()
                self._build_side()
            with (
                ui.splitter(value=40)
                .classes("w-full grow ish-search-split")
                .mark("split") as self.split
            ):
                with (
                    self.split.before,
                    ui.column().classes("w-full h-full gap-0 no-wrap"),
                ):
                    with ui.row().classes("w-full items-center ish-facets") as row:
                        self.facet_row = row.mark("facets")
                    # The list scrolls in its own box, below the facets. It
                    # holds the options alone, in a group for each file. The
                    # empty query and a search that finds nothing draw in a
                    # box of their own.
                    self.listing = (
                        ui.column()
                        .classes("w-full gap-0 ish-results")
                        .props('role=listbox aria-label="Results"')
                        .mark("results")
                    )
                    self.empty_box = (
                        ui.column()
                        .classes("w-full gap-0 ish-results")
                        .mark("empty-box")
                    )
                    self.query.props(f"aria-controls={self.listing.html_id}")
                with self.split.after:
                    self._build_preview()
        # The filters the window remembers show as chips from the start.
        self.show_chips()

    def _build_query(self) -> None:
        self.query = (
            ui.input(
                placeholder=SEARCH_PLACEHOLDER, on_change=lambda e: self.search(e.value)
            )
            # The query is a combobox of the list, so a screen reader
            # names the marked result as ctrl+n and the arrows move it.
            .props(
                'outlined dense autofocus aria-label="Search the tree" '
                "role=combobox aria-autocomplete=list aria-expanded=false"
            )
            .classes("grow ish-query")
            .mark("query")
        )
        with self.query.add_slot("prepend"):
            ui.icon("search").classes("ish-muted")
            self.chips = ui.row().classes("no-wrap items-center gap-1").mark("chips")
        with self.query.add_slot("append"):
            ui.label("/").classes("ish-kbd")
        self.query.on("keydown.down", lambda: self.move(1))
        self.query.on("keydown.up", lambda: self.move(-1))
        self.query.on("keydown.ctrl.n.prevent", lambda: self.move(1))
        self.query.on("keydown.ctrl.p.prevent", lambda: self.move(-1))
        # Alt and Enter ask. The plain Enter listener sees that key too,
        # and leaves it to the listener of the ask.
        self.query.on("keydown.enter", self._enter, args=["altKey"])
        self.query.on("keydown.alt.enter", self.ask_query)
        self.query.on("keydown.esc", lambda: self.query.run_method("blur"))
        self.query.on("keydown", self._query_key, js_handler=QUERY_KEYS_SCRIPT)

    def _build_side(self) -> None:
        """Add the switch of the side the views read: this machine, or the server."""
        with (
            ui.row()
            .classes("no-wrap items-center ish-side shrink-0")
            .props('role=group aria-label="Where to search"')
            .mark("side")
        ):
            self.local_button = (
                ui.button(
                    sentence(side_words(None)),
                    icon="computer",
                    on_click=lambda: self.home.set_remote(False),
                )
                .props("flat no-caps")
                .classes("ish-side-local")
                .mark("side-local")
            )
            chosen = self.home.server_settings
            self.server_button = (
                ui.button(
                    name_of_server(chosen) if chosen.remote else sentence(A_SERVER),
                    icon="dns",
                    on_click=lambda: self.home.set_remote(True),
                )
                .props("flat no-caps")
                .classes("ish-side-server")
                .mark("side-server")
            )
        self.show_side(None)

    def show_side(self, host: str | None) -> None:
        """Mark the side the views read: the server *host*, or this machine."""
        on, off = (self.server_button, self.local_button)
        chosen = self.home.server_settings
        if chosen.remote:
            self.server_button.set_text(name_of_server(chosen))
        if host is None:
            on, off = off, on
        on.classes(add="ish-on")
        on.props("aria-pressed=true")
        off.classes(remove="ish-on")
        off.props("aria-pressed=false")

    def _build_preview(self) -> None:
        with ui.column().classes("w-full h-full gap-0 no-wrap ish-preview"):
            with ui.row().classes(
                "w-full items-end no-wrap ish-preview-head"
            ) as self.head:
                with ui.column().classes("gap-1 ish-preview-name"):
                    self.crumb = (
                        ui.label("").classes("ish-crumb ish-line").mark("crumb")
                    )
                    with ui.row().classes("w-full items-center no-wrap gap-3"):
                        self.title = (
                            ui.label("").classes("ish-title ish-line").mark("title")
                        )
                        self.meta = (
                            ui.label("").classes("ish-muted text-xs ish-meta")
                        ).mark("meta")
                with ui.row().classes("no-wrap gap-2 shrink-0"):
                    for text, run, look, key, does in (
                        ("Copy path", self.copy_path, "outline", COPY_KEY, COPY_TIP),
                        ("Read file", self.read_selected, "outline", "v", READ_TIP),
                        (
                            OPEN_IN_EDITOR,
                            self.open_selected,
                            "unelevated",
                            "o",
                            OPEN_TIP,
                        ),
                    ):
                        with ui.button(text, on_click=run) as button:
                            ui.label(key).classes("ish-kbd")
                        button.props(f"{look} no-caps")
                        button.mark(text.lower().replace(" ", "-"))
                        tip(button, *does, name=text)
                    # The last button is the one that opens.
                    self.open_button = button
            self.preview = (
                ui.html("")
                .classes(f"w-full grow ish-preview-code {CODE_PANE}")
                .mark("preview")
            )
            self.credit = (
                ui.label("").classes("ish-muted text-xs ish-credit").mark("credit")
            )
            self.credit.set_visibility(False)
        self.head.set_visibility(False)

    def key_entries(self) -> list[Entry]:
        """Return the entries of the key bar: the shared actions, and the palette."""
        run = {
            Shared.OPEN: self.open_selected,
            Shared.COPY: self.copy_path,
            Shared.ASK: self.ask_query,
            Shared.COMPLETE: self._complete_clicked,
            Shared.KEYS: self.home.toggle_keys,
        }
        entries = [
            Entry(
                SHARED_KEYS[action],
                BAR_LABELS[action],
                HELP_LABELS[action],
                run[action],
                shown=(
                    self._has_mark if action in (Shared.OPEN, Shared.COPY) else always
                ),
                keep=action is Shared.KEYS,
            )
            for action in SHARED
        ]
        return [
            *entries,
            Entry(OPEN_KEY, "commands", OPEN_HELP, self.home.open_palette),
        ]

    def key_groups(self) -> dict[HelpGroup, Rows]:
        """Return each key of the view, by the group that lists it."""
        return KEYS

    def focus_field(self) -> None:
        """Give the query the focus."""
        self.query.run_method("focus")

    # ------------------------------------------------------------------
    # The query
    # ------------------------------------------------------------------

    def query_text(self, text: str) -> str:
        """Return the whole query: the chosen filters, the chips, and *text*."""
        parts = [self.home.filter_words(), *self.words, text.strip()]
        return " ".join(part for part in parts if part)

    def chip_words(self) -> list[tuple[str, str]]:
        """Return each chip: what it says, and where it comes from.

        The types and labels chosen in the filters of the window are
        chips too, so the query shows each filter a search applies.
        """
        home = self.home
        chips = []
        if home.types:
            chips.append(("type:" + ",".join(home.types), "types"))
        if home.labels:
            chips.append(("label:" + ",".join(home.labels), "labels"))
        chips += [(word, "") for word in self.words]
        return chips

    def show_chips(self) -> None:
        """Draw a chip for each filter, with a button that removes it."""
        self._drawn = self.chip_words()
        self.chips.clear()
        with self.chips:
            for word, chosen in self._drawn:
                with (
                    ui.row().classes("no-wrap items-center gap-0 ish-chip").mark("chip")
                ):
                    ui.label(word)
                    remove = ui.button(
                        icon="close",
                        on_click=lambda w=word, c=chosen: self.remove_chip(w, c),
                    ).props("flat dense round size=xs")
                    remove.mark("chip-remove")
                    tip(remove, f"Remove {word}")

    async def remove_chip(self, word: str, chosen: str = "") -> None:
        """Drop the filter *word*, and search again without it."""
        if chosen:
            setattr(self.home, chosen, [])
            self.home.remember()
        elif word in self.words:
            self.words.remove(word)
        self.show_chips()
        await self.search_now(self.query.value or "")

    async def _drop_last_chip(self) -> None:
        """Drop the last chip the field shows, when Backspace finds it empty.

        A filter the field does not show is never dropped unseen.
        """
        if self._drawn:
            await self.remove_chip(*self._drawn[-1])

    def _query_key(self, event: GenericEventArguments) -> None:
        """Act on a key of the query that the browser decided on, at once.

        A chip must land before the change of the field that follows it.
        Dropping a chip searches again, so it runs as a task of its own.
        """
        key = dict(event.args)
        if "lift" in key:
            self.add_chip(str(key["lift"]))
        elif key.get("preview"):
            self.toggle_preview()
        elif key.get("complete"):
            self.complete()
        elif key.get("drop"):
            background_tasks.create(self._drop_last_chip())

    def add_chip(self, word: str) -> None:
        """Show the filter *word* as a chip. The next search applies it."""
        if word not in self.words:
            self.words.append(word)
        self.show_chips()

    async def search(self, text: str | None) -> None:
        """Search for *text* once the person stops typing."""
        self._generation += 1
        mine = self._generation
        await asyncio.sleep(self.debounce)
        if mine == self._generation:
            await self.search_now(text or "", mine)

    async def search_now(self, text: str, generation: int | None = None) -> None:
        """Search for *text* at once, and show the results of the newest query."""
        home = self.home
        if generation is None:
            self._generation += 1
            generation = self._generation
        query = self.query_text(text)
        # A chip is a word that ended, so only the field holds a half-typed one.
        open_word = bool(text[-1:].strip())
        if not home.stored and not home.remote_on:
            # The index is still opening and held nothing before. It
            # answers the query itself when it is ready.
            return
        loop = asyncio.get_running_loop()
        began = time.perf_counter()
        try:
            found = await self._searcher.submit(
                loop, self._find_if_current, generation, query, open_word
            )
        except Exception as exc:
            log.debug("Traceback:", exc_info=True)
            if generation != self._generation:
                return
            failed = f"The search failed: {exc}"
            self.show_reason(failed, failed=True, again=True)
            home.show_found(failed)
            if home.remote_on and needs_login(exc):
                home.ask_sign_in()
            return
        if found is None or generation != self._generation:
            return
        took = round((time.perf_counter() - began) * 1000)
        query, results, total = found.query, found.results, found.total
        words, _typed = parse_query(query)
        remote = home.remote if home.remote_on else None
        if remote is None:
            home.show_missing(found.missing)
        if found.missing:
            self.show_missing()
            self._answered = query
            home.show_found(found.missing)
            return
        if not query:
            self.show_empty()
            self._answered = query
            if remote is not None:
                # The place beside this text names the server, and the
                # preview says to type. A count of a server is not at hand.
                home.show_found("")
                return
            said = f"{total} chunks"
            if home.note:
                # A tree with no index holds no chunk, and the note says why.
                said = f"{said}. {home.note}" if total else home.note
            home.show_found(said)
            return
        self._shown_query = query
        self._took, self._total = took, total
        if results:
            self.show_results(results, found.kinds, scored=bool(words))
        else:
            self.show_reason(found.why.text, found.why.step)
        self._answered = query
        shown = len(results)
        if remote is not None:
            said = counted(shown, "result") if words else ""
            home.show_found(f"{said}. {found.beside}" if found.beside else said)
            return
        said = counted(shown, "result") if words else f"{shown} of {total} chunks"
        notes = joined(home.note or None, found.beside)
        home.show_found(f"{said}. {notes}" if notes else said)

    def _find_if_current(
        self, generation: int, text: str, open_word: bool
    ) -> Found | None:
        """Search or list, unless a later keystroke has replaced this query.

        With *open_word*, a person can still type on the last word of *text*. While
        that word is a half-typed filter, find what ``to_search()`` says. Return
        None when the list shows that already, and for a filter that no search
        takes, because a half-typed one is no error to report. Read the type of
        each result here too, so the facets cost the page nothing.
        """
        home = self.home
        if generation != self._generation:
            return None
        source = home.source
        remote = home.remote if home.remote_on else None
        if remote is None and home.missing:
            # Another program can build the index meanwhile, so ask again.
            reach = home.session.reach()
            if reach.empty:
                return Found(text, [], missing=str(reach.missing))
        typing = text if open_word else f"{text} "
        wanted = to_search(typing, self._answered, self._offered)
        if wanted is None:
            return None
        text = wanted.strip()
        words, typed = parse_query(text)
        if refused(typed):
            return None
        if not text:
            # An empty query lists nothing. It names the stored count.
            return Found(text, [], 0 if remote is not None else home.session.held())
        # Read what is stored. The window refreshes the tree on a thread
        # of its own, so no search waits for the refresh.
        found, total = find(
            source, text, home.limit, server=remote is not None, ranked=bool(words)
        )
        if found:
            kinds = [source.kind_of(chunk) for chunk, _score in found]
            if remote is not None:
                # The names of the labels of a server are not at hand, so the
                # window names the words of a wordbook alone.
                beside = remote.also_searched(text)
            else:
                beside = home.session.beside_results(text, offered=self._offered)
            return Found(text, found, total, kinds, beside=beside)
        if remote is not None and not words:
            return Found(text, [], why=WORDS_FIRST)
        if remote is None and not home.session.held():
            return Found(text, [], why=Nothing(home.note or EMPTY_INDEX))
        configured = Filters() if remote is not None else home.session.filters_of("")
        return Found(text, [], why=why_empty(text, configured, self._offered))

    def _offered(self, key: str) -> Sequence[str]:
        """Return each value of the filter *key*, as ``kept_values()`` keeps them.

        Call it on the thread of the search, because a read can walk the tree. For
        a server give none, because the names of this machine are not its names.
        """
        if self.home.remote_on:
            return ()
        return kept_values(self._names, key, self.home.session.values)

    def complete(self) -> None:
        """Finish the filter word the query ends in, and name the other choices.

        With nothing to finish and no choice to name, Tab moves the focus
        on, as it does outside a filter word.
        """
        if not self._finish():
            self.query.client.run_javascript(NEXT_CONTROL_SCRIPT)

    def _complete_clicked(self) -> None:
        """Finish the filter word, as Tab does, or say that there is none."""
        if not self._finish():
            ui.notify(NO_FILTER)

    def _finish(self) -> bool:
        """Finish the filter word, name the choices, and return True if one of them."""
        session = self.home.session
        text = self.query.value or ""
        grown = session.complete(text)
        if grown != text:
            self.query.set_value(grown)
        choices = session.candidates(grown)
        if choices:
            ui.notify("  ".join(choices))
        return bool(choices) or grown != text

    # ------------------------------------------------------------------
    # The empty query
    # ------------------------------------------------------------------

    def _clear(self, *, empty_query: bool = False) -> None:
        """Drop the results and the preview, and show the empty box in their place."""
        self.results, self.kinds, self.order = [], [], []
        self._rows = {}
        self.selected = -1
        self.empty_shown = empty_query
        self._answered = None
        self.facet_row.clear()
        self.facet_row.set_visibility(False)
        self._show_preview(None)
        self.listing.clear()
        self.listing.set_visibility(False)
        self.query.props("aria-expanded=false", remove="aria-activedescendant")
        self.empty_box.clear()
        self.empty_box.set_visibility(True)

    def show_reason(
        self, text: str, step: str = "", *, failed: bool = False, again: bool = False
    ) -> None:
        """Say *text*, why no result shows, and *step*, what helps, below it.

        *failed* marks a failure. With *again*, a button runs the search again.
        """
        self._clear()
        with self.empty_box, ui.column().classes("w-full items-start gap-3 p-4"):
            ui.label(text).classes(
                "ish-wrap ish-level-fail" if failed else "ish-wrap"
            ).mark("no-results")
            if step:
                ui.label(step).classes("ish-wrap ish-muted").mark("next-step")
            if again:
                ui.button(TRY_AGAIN, on_click=self.home.search_again).props(
                    "no-caps outline"
                ).mark("try-again-search")

    def show_missing(self) -> None:
        """Say that the open tree has no index, and offer to build it."""
        self._clear()
        with self.empty_box, ui.column().classes("w-full p-4"):
            self.offer.draw(self.home.missing)

    def show_empty(self) -> None:
        """Show the queries searched last, and the trees of this machine.

        The server side shows its own queries, and no tree of this machine.
        """
        home = self.home
        self._clear(empty_query=True)
        with (
            self.empty_box,
            ui.column().classes("w-full gap-1 ish-empty").mark("empty"),
        ):
            ui.label("Recent searches").classes("ish-caps")
            if not home.queries:
                ui.label("The queries you search show here.").classes(
                    "ish-muted text-sm"
                )
            for query in home.queries[:RECENT_QUERIES]:
                ui.button(
                    query, icon="history", on_click=lambda q=query: self.use_query(q)
                ).props("flat no-caps align=left").classes("ish-recent").mark(
                    "recent-query"
                )
            if home.remote_on:
                return
            ui.label("Trees").classes("ish-caps pt-4")
            watched = [Path(t).expanduser() for t in home.session.settings.watch_trees]
            for tree in listed(home.trees, watched):
                self._tree_row(tree, watched=tree in watched)

    def _tree_row(self, tree: Path, *, watched: bool) -> None:
        open_now = tree == self.home.session.path
        button = ui.button(on_click=lambda t=tree: self.home.open_tree(t))
        button.props("flat no-caps align=left")
        with (
            labelled(button, f"Open {tree.name}")
            .classes("ish-recent")
            .mark("empty-tree") as row
        ):
            ui.icon("folder_open")
            with ui.column().classes("gap-0 items-start min-w-0"):
                ui.label(tree.name or str(tree)).classes("font-medium")
                ui.label(short_path(tree)).classes("ish-muted text-xs ish-line")
            if open_now:
                ui.label("open").classes("ish-pill ish-open text-xs shrink-0")
            if watched:
                ui.label("watched").classes("ish-pill text-xs shrink-0")
        if open_now:
            row.disable()

    async def use_query(self, query: str) -> None:
        """Search again for a query searched before, with its filters as chips."""
        words, rest = lift_filters(query + " ")
        self.words = words
        self.show_chips()
        rest = rest.strip()
        if (self.query.value or "") != rest:
            self.query.set_value(rest)
        else:
            await self.search_now(rest)

    def keep_query(self) -> None:
        """Remember the query of the results the person uses, newest first."""
        query = " ".join([*self.words, (self.query.value or "").strip()]).strip()
        queries = self.home.queries
        if not query or (queries and queries[0] == query):
            return
        self.home.queries = [query, *[q for q in queries if q != query]][
            :RECENT_QUERIES
        ]
        self.home.remember()

    # ------------------------------------------------------------------
    # The results
    # ------------------------------------------------------------------

    def forget(self, *, tree: bool) -> None:
        """For a new *tree*, drop the query in flight and show no result.

        For a new side, keep the results until the next search replaces them.
        """
        self._names = {}
        # What the list still shows is no answer of the new tree or side.
        self._answered = None
        if tree:
            self._generation += 1
            self.show_results([], [], scored=False)

    def show_results(
        self,
        results: list[Match],
        kinds: list[str],
        *,
        scored: bool,
    ) -> None:
        """Fill the list with *results* by file, and preview the first one.

        With no result, the empty box stands in place of the list.
        """
        if not results:
            self._clear()
            return
        self.empty_shown = False
        self.results = results
        self.kinds = kinds
        self._scored = scored
        if self.facet not in kinds:
            self.facet = ""
        self._show_facets()
        self._fill()

    def counted(self) -> str:
        """Return what the line above the list says of the results shown.

        A facet counts the results of this page alone, and says so.
        """
        shown = len(self.results)
        if not self._scored:
            return f"{shown} of {self._total} chunks"
        if self.facet:
            alone = sum(kind == self.facet for kind in self.kinds)
            return f"{alone} of {shown} on this page · {self._took} ms"
        return f"{counted(shown, 'result')} · {self._took} ms"

    def _show_facets(self) -> None:
        self.facet_row.clear()
        self.facet_row.set_visibility(True)
        with self.facet_row:
            self.count = (
                ui.label(self.counted()).classes("ish-muted text-xs pr-2").mark("count")
            )
            with (
                ui.row()
                .classes("items-center gap-1")
                .props('role=group aria-label="Types on this page"')
            ):
                self._facet_button("", f"All {len(self.results)}")
                for kind, count in facets(self.kinds):
                    self._facet_button(kind, f"{facet_label(kind)} {count}")
            if self.facet:
                ui.button(
                    f"Search all {facet_label(self.facet).lower()}",
                    on_click=lambda: self.search_type(self.facet),
                ).props("flat dense no-caps").classes("ish-search-all").mark(
                    "facet-search-all"
                )

    def _facet_button(self, kind: str, text: str) -> None:
        on = kind == self.facet
        button = (
            ui.button(text, on_click=lambda k=kind: self.choose_facet(k))
            .props(f"flat dense no-caps aria-pressed={'true' if on else 'false'}")
            .classes("ish-facet")
            .mark(f"facet-{kind or 'all'}")
        )
        if on:
            button.classes(add="ish-on")
        if kind:
            button.tooltip(f"Show the {facet_label(kind).lower()} of this page")

    async def choose_facet(self, kind: str) -> None:
        """Show the results of type *kind* alone, or every result when empty.

        A second click on the facet shown searches the whole tree for it.
        """
        if kind and kind == self.facet:
            await self.search_type(kind)
            return
        self.facet = kind
        self._show_facets()
        self._fill()

    async def search_type(self, kind: str) -> None:
        """Search the whole tree for results of type *kind*, as a chip of the query."""
        self.facet = ""
        self.add_chip(f"type:{kind}")
        await self.search_now(self.query.value or "")

    def _fill(self) -> None:
        """Draw the results of the facet, grouped by file, and mark the first.

        Each row is one element, and each heading one more. The page
        holds ``limit`` results at most, as the search gives them,
        because a widget for each chunk of a large tree costs seconds
        before the first keystroke.
        """
        session = self.home.session
        results = self.results
        self._rows = {}
        self.order = []
        self.listing.clear()
        with self.listing:
            for group in group_by_file(results):
                members = [
                    i
                    for i in group.members
                    if not self.facet or self.kinds[i] == self.facet
                ]
                if not members:
                    continue
                shown = display_path(
                    group.path, session.path, session.files, openable=False
                )
                # A group of options for each file, named by its path. The
                # heading shows the path, so a screen reader skips it.
                box = ui.column().classes("w-full gap-0").props("role=group")
                box._props["aria-label"] = str(shown)
                with box:
                    ui.html(heading_html(shown, len(members)), sanitize=False).classes(
                        "ish-group"
                    ).props("aria-hidden=true").mark("group")
                    for index in members:
                        self._rows[index] = self._row(index)
                        self.order.append(index)
        self.listing.set_visibility(True)
        self.empty_box.clear()
        self.empty_box.set_visibility(False)
        self.query.props("aria-expanded=true", remove="aria-activedescendant")
        self.selected = -1
        self.select(self.order[0])

    def _row(self, index: int) -> Any:
        """Add the row of the result at *index*: one element, an option."""
        chunk, score = self.results[index]
        return (
            ui.html(
                row_html(
                    kind_label(chunk.kind),
                    symbol_of(chunk),
                    lines_of(chunk),
                    score if self._scored else None,
                ),
                sanitize=False,
            )
            .classes("ish-result")
            .props("role=option aria-selected=false tabindex=-1")
            .on("click", lambda e: self._clicked(index, e), js_handler=ROW_SCRIPT)
            .mark(f"result-{index}")
        )

    def _clicked(self, index: int, event: GenericEventArguments) -> None:
        """Mark, read, or open the result at *index*, as ``ROW_SCRIPT`` decided."""
        did = event.args or {}
        if did.get("open"):
            if index != self.selected:
                self.select(index)
            self.open_selected()
        else:
            self.select(index, open_it=True)

    def select(self, index: int, *, open_it: bool = False) -> None:
        """Mark the result at *index*, and show its source in the preview.

        With *open_it*, as for a click, a result that is already marked shows
        its file in the window.
        """
        if index not in self._rows:
            return
        if open_it and index == self.selected:
            self.read_selected()
            return
        if self.selected in self._rows:
            before = self._rows[self.selected]
            before.classes(remove="ish-selected")
            before.props("aria-selected=false tabindex=-1")
        self.selected = index
        row = self._rows[index]
        row.classes(add="ish-selected")
        # The marked row is the one Tab reaches in the list, and the one
        # the combobox names.
        row.props("aria-selected=true tabindex=0")
        self.query.props(f"aria-activedescendant={row.html_id}")
        row.client.run_javascript(REVEAL_SCRIPT.replace("ID", str(row.id)))
        if open_it:
            self.keep_query()
        self._show_preview(index)

    def _show_preview(self, index: int | None) -> None:
        """Show the result at *index* in the preview, or nothing for None."""
        self.home.refresh_keys()
        if index is None:
            self.crumb.set_text("")
            self.title.set_text("")
            self.meta.set_text("")
            self.preview.set_content(NOTHING_MARKED if self.empty_shown else "")
            self.head.set_visibility(False)
            self.credit.set_visibility(False)
            return
        chunk = self.results[index].chunk
        session = self.home.session
        shown = display_path(chunk.path, session.path, session.files)
        self.crumb.set_text("  /  ".join(shown.parts))
        self.title.set_text(symbol_of(chunk))
        # A doc names its section in the font of text, as the mockup does.
        if self.home.wraps(chunk):
            self.title.classes(add="ish-title-doc")
        else:
            self.title.classes(remove="ish-title-doc")
        where = (
            f"lines {chunk.start_line}–{chunk.end_line}"
            if chunk.place is None
            else lines_of(chunk)
        )
        self.meta.set_text(f"{kind_label(chunk.kind)} · {where}")
        self.preview.set_content(self.home.source_html(chunk, self._shown_query))
        # The preview read the source, so this asks no server.
        page = self.home.source.page_of(chunk)
        label = OPEN_PAGE if page else OPEN_IN_EDITOR
        self.open_button.set_text(label)
        tip(self.open_button, *(OPEN_PAGE_TIP if page else OPEN_TIP), name=label)
        credits = credit_lines([chunk.path], self.home.source.credit_of)
        self.credit.set_text(" ".join(credits))
        self.credit.set_visibility(bool(credits))
        self.head.set_visibility(True)

    def move(self, delta: int) -> None:
        """Move the mark by *delta* in the order of the list."""
        if not self.order:
            return
        at = self.order.index(self.selected) if self.selected in self.order else 0
        target = self.order[max(0, min(len(self.order) - 1, at + delta))]
        self.select(target)
        self.keep_query()

    def read_selected(self) -> None:
        """Show the whole file of the marked result in the window, at its lines."""
        if 0 <= self.selected < len(self.results):
            self.keep_query()
            self.home.read_in_window(
                self.results[self.selected].chunk, self._shown_query
            )

    def open_selected(self) -> None:
        """Open the marked result in the editor, at its first line, or its web page."""
        if self._has_mark():
            self.keep_query()
            self.home.open_in_editor(self.results[self.selected].chunk)

    def _enter(self, event: GenericEventArguments) -> None:
        """Open the marked result on Enter, unless Alt holds it for the ask."""
        if not (event.args or {}).get("altKey"):
            self.open_selected()

    async def ask_query(self) -> None:
        """Take the query, with its filters, to Chat as the first question.

        An empty query asks nothing.
        """
        if not asks_about(self.query.value or ""):
            ui.notify(nothing_to_ask(ASK_KEYS_WINDOW))
            return
        query = self.query_text(self.query.value or "")
        self.keep_query()
        await self.home.ask_in_chat(query)

    def _has_mark(self) -> bool:
        """Return True while a result is marked."""
        return 0 <= self.selected < len(self.results)

    def copy_path(self) -> None:
        """Copy the place of the marked result, for ``ctrl+y``, ``y``, and a click."""
        if self._has_mark():
            self.keep_query()
            self.home.copy_place(self.results[self.selected].chunk)

    def toggle_preview(self) -> None:
        """Show or hide the preview, and give the list its width."""
        self.preview_shown = not self.preview_shown
        if self.preview_shown:
            self.split.classes(remove="ish-no-preview")
        else:
            self.split.classes(add="ish-no-preview")

    # ------------------------------------------------------------------
    # Keys
    # ------------------------------------------------------------------

    def on_key(self, event: KeyEventArguments) -> None:
        """Answer a key pressed outside a text field, while Search shows.

        The keyboard element ignores a key while a field has the focus,
        so a letter typed in the query never moves the list. A key does
        nothing while a dialog is open.
        """
        if not event.action.keydown or self.home.tabs.value != "search":
            return
        if dialog_open(self.keys.client):
            return
        name = event.key.name
        ctrl = event.modifiers.ctrl
        if ctrl and name in ("n", "p"):
            self.move(1 if name == "n" else -1)
            return
        if event.modifiers.alt and event.key.code == "KeyP":
            self.toggle_preview()
            return
        if name == "Enter" and event.modifiers.alt:
            background_tasks.create(self.ask_query())
            return
        if ctrl or event.modifiers.alt or event.modifiers.meta:
            return
        if name == "/":
            self.focus_field()
        elif name in ("j", "ArrowDown"):
            self.move(1)
        elif name in ("k", "ArrowUp"):
            self.move(-1)
        elif name in ("Enter", "o"):
            self.open_selected()
        elif name == "v":
            self.read_selected()
        elif name == "y":
            self.copy_path()
