"""Test the Search view of ``ish gui`` through NiceGUI's simulated user.

The results group by file, the preview marks the lines that hold a word
of the query, the filters show as chips, the types as facets, and the
keys of the picker move through the list. An empty query shows the
queries searched last and the trees.
"""

import asyncio
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from nicegui import ui
from nicegui.testing.user import User

from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.interfaces.gui import app, search, theme
from ish.interfaces.gui import state as gui_state
from ish.settings import Settings
from tests.unit.interfaces.gui.test_app import (
    FakeRemote,
    FakeSession,
    Opened,
    chunk,
    every_chunk,
    help_key,
    labels,
    opened_all,
    ready,
    simulate,
    typed,
    with_server,
)

STATE = Path("state") / "gui.json"


def in_file(symbol: str, file: str, line: int = 1, **kw: Any) -> Chunk:
    """Return a chunk named *symbol* in *file* of the tree."""
    return replace(chunk(symbol, line, **kw), path=Path(f"/tree/src/{file}"))


def by_language(chunk: Chunk) -> str:
    return "doc" if chunk.language == "markdown" else "code"


def press(user: User, key: str, code: str = "", **modifiers: bool) -> None:
    """Press *key* outside a text field, as the keyboard element reports it."""
    for action in ("keydown", "keyup"):
        user.find(marker="keys").trigger(
            "key",
            {
                "action": action,
                "repeat": False,
                "altKey": modifiers.get("alt", False),
                "ctrlKey": modifiers.get("ctrl", False),
                "metaKey": False,
                "shiftKey": False,
                "key": key,
                "code": code,
                "location": 0,
            },
        )


def chip_texts(window: app.Window) -> list[str]:
    """Return the text of each chip the query field shows."""
    chips = window.search_view.chips.descendants()
    return [e.text for e in chips if isinstance(e, ui.label)]


async def until(test: Any) -> None:
    """Wait until *test* holds, as a handler that a click starts runs."""
    for _ in range(50):
        if test():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("The window never got there.")


def calls_of(element: Any) -> list[str]:
    """Record each method of the browser that *element* asks to run."""
    called: list[str] = []
    element.run_method = lambda name, *args: called.append(name)
    return called


class TestGroupedByFile:
    def test_a_file_shows_once_with_its_results_below_it(self, tmp_path: Path) -> None:
        session = FakeSession(
            [
                in_file("alpha", "a.py"),
                in_file("gamma", "g.py"),
                in_file("beta", "a.py", 5),
            ]
        )

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            assert labels(window) == ["alpha", "gamma", "beta"]
            # The list follows the files: alpha and beta in a.py, then gamma.
            assert view.order == [0, 2, 1]
            groups = sorted(user.find(marker="group").elements, key=lambda h: h.id)
            headings = [h.content for h in groups]
            assert len(headings) == 2
            assert '<span class="ish-folder">src/</span>' in headings[0]
            assert '<span class="ish-file">a.py</span>' in headings[0]
            assert '<span class="ish-count">2 matches</span>' in headings[0]
            assert '<span class="ish-count">1 match</span>' in headings[1]
            await user.should_see("3 results · ", marker="count")

        simulate(session, test, tmp_path)

    def test_a_file_at_the_top_of_the_tree_has_no_folder(self) -> None:
        html = search.heading_html(Path("README.md"), 1)
        assert '<span class="ish-folder"></span>' in html

    def test_a_row_escapes_what_a_file_holds(self) -> None:
        html = search.row_html("function", "<b>", "1-2", None)
        assert "&lt;b&gt;" in html
        assert "ish-score" not in html

    def test_a_score_out_of_range_fills_the_bar_within_it(self) -> None:
        assert "--ish-fill: 100%" in search.row_html("f", "x", "1-2", 1.4)
        assert "--ish-fill: 0%" in search.row_html("f", "x", "1-2", -0.2)


class TestThePageCap:
    def test_a_listing_mounts_a_page_and_names_the_total(self, tmp_path: Path) -> None:
        """One widget for each chunk cost 2.4 s before the first keystroke."""
        session = FakeSession([chunk(f"c{n:02d}") for n in range(60)])

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("type:code")
            assert len(window.search_view.order) == window.limit == 50
            assert len(user.find(marker="group").elements) == 50
            await user.should_see("50 of 60 chunks", marker="count")
            await user.should_see("50 of 60 chunks", marker="status")
            # A listing has no score, so its rows show no bar.
            assert "ish-score" not in window.search_view._rows[0].content

        simulate(session, test, tmp_path)


class TestTheHits:
    def test_a_line_that_holds_a_word_of_the_query_is_marked(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("alp")
            content = window.search_view.preview.content
            assert content.count('class="ish-lit"') == 1
            assert '<span class="ish-lit"><span class="linenos">1</span>' in content

        simulate(FakeSession(), test, tmp_path)

    def test_each_line_of_the_result_is_marked(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("alp")
            content = window.search_view.preview.content
            assert content.count('class="ish-mark"') == content.count('class="linenos"')

        simulate(FakeSession(), test, tmp_path)

    def test_a_message_in_place_of_the_source_gets_no_mark(
        self, tmp_path: Path
    ) -> None:
        from dataclasses import replace

        gone = replace(chunk("gone"), text="")

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("gone")
            content = window.search_view.preview.content
            assert "exists" in content
            assert "ish-mark" not in content
            assert 'class="ish-lit"' not in content

        simulate(FakeSession([gone]), test, tmp_path)

    def test_the_preview_is_a_pane_the_code_fills(self, tmp_path: Path) -> None:
        """The background of a code style stopped at the width of the pane.

        The block of code was as wide as the pane and as tall as its
        lines, so a long line and a short source showed past its end.
        """

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            assert theme.CODE_PANE in window.search_view.preview.classes

        simulate(FakeSession(), test, tmp_path)

    def test_a_filter_word_is_no_hit(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("type:code")
            content = window.search_view.preview.content
            assert content.count('class="ish-mark"') == content.count('class="linenos"')
            assert 'class="ish-mark"' in content
            assert 'class="ish-lit"' not in content

        simulate(FakeSession(), test, tmp_path)


class TestChips:
    def test_a_word_the_browser_lifts_turns_into_a_chip(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            # The browser sends the word, then the field without it.
            user.find(marker="query").trigger("keydown", {"lift": "lang:python"})
            assert view.words == ["lang:python"]
            await user.should_see("lang:python", marker="chip")
            # The same word again adds no second chip.
            view.add_chip("lang:python")
            assert view.words == ["lang:python"]
            await typed(window, "bet", "beta")
            assert view.query_text("bet") == "lang:python bet"

        simulate(FakeSession(), test, tmp_path)

    def test_a_fast_burst_loses_no_letter(self, tmp_path: Path) -> None:
        """A fast burst of keys keeps every letter, and the chip comes first."""
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            field = user.find(marker="query")
            # Each event of a burst, in the order the browser sends them,
            # with no wait between two keys.
            field.type("type:code")
            field.trigger("keydown", {"lift": "type:code"})
            view.query.set_value("")
            for letter in "beta":
                field.type(letter)
            await typed(window, "beta", "beta")
            assert view.query.value == "beta"
            assert view.words == ["type:code"]
            assert session.searched[-1] == "beta"

        simulate(session, test, tmp_path)

    def test_a_chip_removes_its_filter(self, tmp_path: Path) -> None:
        session = FakeSession([chunk("alpha"), chunk("guide", language="markdown")])

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            # The field changes after the browser lifts a word, and searches.
            view.add_chip("type:doc")
            await view.search_now("")
            assert labels(window) == ["guide"]
            user.find(marker="chip-remove").click()
            for _ in range(50):
                if labels(window) == []:
                    break
                await asyncio.sleep(0.02)
            assert view.words == []
            assert view.empty_shown
            # A word that is gone already changes nothing.
            await view.remove_chip("type:doc")
            assert view.words == []

        simulate(session, test, tmp_path)

    def test_the_filters_of_the_window_are_chips_too(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            window.types, window.labels = ["doc"], ["hwe", "sys"]
            view.add_chip("under:src/")
            assert view.chip_words() == [
                ("type:doc", "types"),
                ("label:hwe,sys", "labels"),
                ("under:src/", ""),
            ]
            await view.remove_chip("label:hwe,sys", "labels")
            assert window.labels == []
            saved = gui_state.load(tmp_path / STATE)
            assert (saved.types, saved.labels) == (["doc"], [])

        simulate(FakeSession(), test, tmp_path)

    def test_a_label_left_out_is_a_chip_that_goes_away(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            window.labels = ["hwe", "-old"]
            view.add_chip("label:-draft")
            assert view.chip_words() == [
                ("label:hwe,-old", "labels"),
                ("label:-draft", ""),
            ]
            await view.remove_chip("label:-draft")
            await view.remove_chip("label:hwe,-old", "labels")
            assert (window.labels, view.words) == ([], [])

        simulate(FakeSession(), test, tmp_path)

    def test_backspace_in_an_empty_field_removes_the_last_chip(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            window.types = ["doc"]
            view.show_chips()
            view.add_chip("lang:python")
            user.find(marker="query").trigger("keydown", {"drop": True})
            for _ in range(50):
                if not view.words:
                    break
                await asyncio.sleep(0.02)
            assert view.words == []
            await view._drop_last_chip()
            assert window.types == []
            await view._drop_last_chip()
            assert view.chip_words() == []

        simulate(FakeSession(), test, tmp_path)

    def test_a_stored_query_gives_its_filter_words_as_chips(self) -> None:
        assert search.lift_filters("fuse type:code rank") == (
            ["type:code"],
            "fuse rank",
        )
        assert search.lift_filters("plain words") == ([], "plain words")


class TestNoFilterIsHidden:
    """A filter chosen in Chat narrowed Search with no chip, and Backspace lost it."""

    def test_the_filters_of_the_state_show_as_chips_at_the_start(
        self, tmp_path: Path
    ) -> None:
        gui_state.save(tmp_path / STATE, gui_state.State(types=["doc"]))

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            assert chip_texts(window) == ["type:doc"]

        simulate(FakeSession(), test, tmp_path)

    def test_a_filter_chosen_in_chat_shows_as_a_chip(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window._filter_fields[0][1].set_value(["doc"])
            await until(lambda: chip_texts(window) == ["type:doc"])

        simulate(FakeSession(), test, tmp_path)

    def test_the_other_side_shows_its_own_chips(self, tmp_path: Path) -> None:
        gui_state.save(
            tmp_path / STATE, gui_state.State(types=["doc"], remote_types=["spec"])
        )

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(True)
            assert window.search_view.chip_words() == [("type:spec", "types")]
            assert chip_texts(window) == ["type:spec"]

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_backspace_drops_no_filter_the_field_does_not_show(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            # A filter set behind the back of the field, with no redraw.
            window.types = ["doc"]
            await view._drop_last_chip()
            assert window.types == ["doc"]

        simulate(FakeSession(), test, tmp_path)


class TestFacets:
    def session(self) -> FakeSession:
        session = FakeSession(
            [chunk("alpha"), chunk("manual", language="markdown"), chunk("gamma")]
        )
        session.kind_of = by_language
        return session

    def test_the_types_of_the_results_show_with_their_counts(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            await user.should_see("All 3", marker="facet-all")
            await user.should_see("Code 2", marker="facet-code")
            await user.should_see("Docs 1", marker="facet-doc")

        simulate(self.session(), test, tmp_path)

    def test_a_facet_shows_its_type_alone_and_all_shows_every_result(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            await user.should_see("3 results · ", marker="count")
            user.find(marker="facet-doc").click()
            await until(lambda: view.facet == "doc")
            assert view.order == [1]
            assert view.selected == 1
            # The count says the facet reads this page alone.
            await user.should_see("1 of 3 on this page · ", marker="count")
            doc = user.find(marker="facet-doc").elements.pop()
            assert "ish-on" in doc.classes
            assert doc.props["aria-pressed"] == "true"
            every = user.find(marker="facet-all").elements.pop()
            assert every.props["aria-pressed"] == "false"
            # A search that finds no doc shows every result again.
            await view.search_now("alp")
            assert view.facet == ""
            user.find(marker="facet-all").click()
            await until(lambda: view.order == [0])

        simulate(self.session(), test, tmp_path)

    def test_a_second_click_searches_the_whole_tree_for_the_type(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            user.find(marker="facet-doc").click()
            await until(lambda: view.facet == "doc")
            await user.should_see("Search all docs", marker="facet-search-all")
            user.find(marker="facet-doc").click()
            for _ in range(50):
                if view.words:
                    break
                await asyncio.sleep(0.02)
            assert view.words == ["type:doc"]
            assert view.facet == ""
            await user.should_see("type:doc", marker="chip")
            assert labels(window) == ["manual"]
            # Search all does the same from its own button.
            view.words = []
            await view.search_now("a")
            await view.choose_facet("code")
            user.find(marker="facet-search-all").click()
            for _ in range(50):
                if view.words:
                    break
                await asyncio.sleep(0.02)
            assert view.words == ["type:code"]

        simulate(self.session(), test, tmp_path)

    def test_the_built_in_types_come_first(self) -> None:
        kinds = ["spec", "code", "doc", "code", "test", "config"]
        assert search.facets(kinds) == [
            ("code", 2),
            ("test", 1),
            ("doc", 1),
            ("config", 1),
            ("spec", 1),
        ]
        assert search.facet_label("spec") == "Spec"
        assert search.facet_label("test") == "Tests"


class TestKeys:
    def test_j_and_k_move_in_the_order_of_the_list(self, tmp_path: Path) -> None:
        session = FakeSession(
            [
                in_file("alpha", "a.py"),
                in_file("gamma", "g.py"),
                in_file("beta", "a.py", 5),
            ]
        )

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            press(user, "j")
            assert view.selected == 2
            press(user, "j")
            assert view.selected == 1
            press(user, "j")
            assert view.selected == 1
            press(user, "k")
            assert view.selected == 2
            press(user, "ArrowUp")
            assert view.selected == 0
            press(user, "ArrowDown")
            assert view.selected == 2

        simulate(session, test, tmp_path)

    def test_ctrl_n_and_ctrl_p_move_outside_the_query_and_in_it(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            press(user, "n", ctrl=True)
            assert view.selected == 1
            press(user, "p", ctrl=True)
            assert view.selected == 0
            user.find(marker="query").trigger("keydown.ctrl.n.prevent")
            assert view.selected == 1
            user.find(marker="query").trigger("keydown.ctrl.p.prevent")
            assert view.selected == 0

        simulate(FakeSession(), test, tmp_path)

    def test_enter_and_o_open_and_y_copies(self, tmp_path: Path) -> None:
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            press(user, "Enter")
            press(user, "j")
            press(user, "o")
            await opened_all()
            assert [file for _words, file in opened.commands] == [
                Path("/tree/src/alpha.py"),
                Path("/tree/src/beta.py"),
            ]
            press(user, "y")
            await user.should_see("Copied")

        simulate(FakeSession(), test, tmp_path, start=opened)

    def test_alt_p_shows_or_hides_the_preview_and_tab_moves_the_focus(
        self, tmp_path: Path
    ) -> None:
        """alt+p shows or hides the preview, and Tab moves the focus on."""

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            press(user, "Tab")
            assert view.preview_shown
            press(user, "π", code="KeyP", alt=True)
            assert not view.preview_shown
            assert "ish-no-preview" in view.split.classes
            user.find(marker="query").trigger("keydown", {"preview": True})
            assert view.preview_shown
            assert "ish-no-preview" not in view.split.classes
            assert 'event.key === "Tab"' not in search.KEYS_SCRIPT
            # A key the browser does not name does nothing.
            user.find(marker="query").trigger("keydown", {})
            assert view.preview_shown

        simulate(FakeSession(), test, tmp_path)

    def test_alt_enter_outside_the_query_asks_too(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            asked: list[str] = []

            async def ask_in_chat(question: str) -> None:
                asked.append(question)

            window.ask_in_chat = ask_in_chat  # type: ignore[method-assign]
            window.search_view.query.set_value("what resets?")
            press(user, "Enter", alt=True)
            for _ in range(100):
                if asked:
                    break
                await asyncio.sleep(0.02)
            assert asked == ["what resets?"]

        simulate(FakeSession(), test, tmp_path)

    def test_the_shared_keys_come_first_in_the_order_of_the_vocabulary(self) -> None:
        assert [(str(action), key) for action, key in search.SHARED_KEYS.items()] == [
            ("open", "Enter"),
            ("copy", "ctrl+y"),
            ("ask", "alt+Enter"),
            ("complete", "Tab"),
            ("keys", "F1"),
        ]

    def test_f1_shows_the_keys_outside_and_inside_the_query(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            help_key(user, window)
            await user.should_see(marker="key-overlay")
            for dialog in list(user.find(ui.dialog).elements):
                dialog.close()
            window.search_view.query.run_method("focus")
            help_key(user, window)
            await user.should_see(marker="key-overlay")

        simulate(FakeSession(), test, tmp_path)

    def test_a_key_moves_nothing_while_a_dialog_is_open(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            help_key(user, window)
            await user.should_see(marker="key-overlay")
            press(user, "j")
            help_key(user, window)
            assert view.selected == 0
            assert len(user.find(marker="key-overlay").elements) == 1
            for dialog in list(user.find(ui.dialog).elements):
                dialog.close()
            press(user, "j")
            assert view.selected == 1

        simulate(FakeSession(), test, tmp_path)

    def test_the_query_is_a_combobox_that_names_the_marked_option(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            query = view.query.props
            assert (query["role"], query["aria-controls"]) == (
                "combobox",
                view.listing.html_id,
            )
            assert query["aria-expanded"] == "false"
            assert "aria-activedescendant" not in query
            await view.search_now("a")
            assert query["aria-expanded"] == "true"
            assert query["aria-activedescendant"] == view._rows[0].html_id
            press(user, "j")
            assert query["aria-activedescendant"] == view._rows[1].html_id
            await view.search_now("")
            assert query["aria-expanded"] == "false"
            assert "aria-activedescendant" not in query

        simulate(FakeSession(), test, tmp_path)

    def test_the_listbox_holds_a_group_of_options_for_each_file(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession([in_file("alpha", "a.py"), in_file("beta", "a.py", 5)])

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            (box,) = view.listing.default_slot.children
            assert (box.props["role"], box.props["aria-label"]) == ("group", "src/a.py")
            heading, *rows = box.default_slot.children
            assert heading.props["aria-hidden"] == "true"
            assert [r.props["role"] for r in rows] == ["option", "option"]

        simulate(session, test, tmp_path)

    def test_the_empty_query_and_no_result_draw_outside_the_listbox(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            assert not view.listing.visible
            assert view.empty_box.visible
            assert not view.listing.default_slot.children
            await view.search_now("zzz")
            await user.should_see("No results for zzz.")
            assert not view.listing.visible
            assert view.empty_box.visible
            await view.search_now("a")
            assert view.listing.visible
            assert not view.empty_box.visible

        simulate(FakeSession(), test, tmp_path)

    def test_a_new_search_gives_the_focus_of_the_list_to_its_mark(
        self, tmp_path: Path
    ) -> None:
        """A new list took the focus from the row it replaced, to the page."""

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            sent: list[str] = []
            view.listing.client.run_javascript = lambda code, *args, **kwargs: (
                sent.append(code)
            )
            await view.search_now("bet")
            (marked,) = view._rows.values()
            # The mark of the new list takes the focus that fell to the page.
            assert sent == [search.REVEAL_SCRIPT.replace("ID", str(marked.id))]
            assert "window.ishListFocus" in search.KEYS_SCRIPT

        simulate(FakeSession(), test, tmp_path)

    def test_a_row_is_an_option_of_a_listbox(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            assert view.listing.props["role"] == "listbox"
            rows = view._rows
            assert rows[0].props["role"] == "option"
            assert (rows[0].props["aria-selected"], rows[0].props["tabindex"]) == (
                "true",
                "0",
            )
            press(user, "j")
            assert (rows[0].props["aria-selected"], rows[0].props["tabindex"]) == (
                "false",
                "-1",
            )
            assert rows[1].props["aria-selected"] == "true"

        simulate(FakeSession(), test, tmp_path)

    def test_a_question_mark_shows_every_key(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            help_key(user, window)
            await user.should_see(marker="key-overlay")
            shown = {
                label.text
                for label in window.key_card.dialog.descendants()
                if isinstance(label, ui.label)
            }
            for rows in search.KEYS.values():
                for caps, what in rows:
                    assert {*caps, what} <= shown
            for dialog in list(user.find(ui.dialog).elements):
                dialog.close()

        simulate(FakeSession(), test, tmp_path)

    def test_the_slash_goes_to_the_query_and_esc_leaves_it(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            called = calls_of(window.search_view.query)
            press(user, "/")
            user.find(marker="query").trigger("keydown.esc")
            assert called == ["focus", "blur"]

        simulate(FakeSession(), test, tmp_path)

    def test_a_key_does_nothing_in_another_view_or_with_a_modifier(
        self, tmp_path: Path
    ) -> None:
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            press(user, "j", alt=True)
            press(user, "x", ctrl=True)
            press(user, "x")
            assert view.selected == 0
            window.tabs.set_value("chat")
            press(user, "j")
            press(user, "Enter")
            assert view.selected == 0
            await opened_all()
            assert opened.commands == []

        simulate(FakeSession(), test, tmp_path, start=opened)

    def test_each_key_bar_shows_with_its_view_alone(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)

            def shown() -> list[str]:
                return [n for n, bar in window.key_bars.items() if bar.box.visible]

            assert shown() == ["search"]
            window.tabs.set_value("chat")
            assert shown() == ["chat"]
            window.tabs.set_value("trees")
            assert shown() == []

        simulate(FakeSession(), test, tmp_path)


class TestASearchThatFails:
    """The results of the query before stayed, as if they answered this one."""

    def test_the_reason_stands_where_the_results_would(self, tmp_path: Path) -> None:
        reason = "the embedder does not answer at http://127.0.0.1:9"
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            assert labels(window) == ["alpha", "beta"]
            session._fail_search = reason
            await view.search_now("alpha")
            assert view.results == []
            assert not view.listing.default_slot.children
            assert not view.listing.visible
            assert view.query.props["aria-expanded"] == "false"
            assert view.empty_box.visible
            await user.should_see(f"The search failed: {reason}", marker="no-results")
            await user.should_not_see("No results.")
            # A long reason, such as one with a path, wraps in the list.
            (said,) = user.find(marker="no-results").elements
            assert "ish-wrap" in said.classes
            # No source of the query before shows, and no key opens one.
            assert not view.facet_row.visible
            assert not view.head.visible
            assert view.preview.content == ""
            session._fail_search = ""
            await view.search_now("alpha")
            assert labels(window) == ["alpha"]
            await user.should_not_see("The search failed", marker="no-results")

        simulate(session, test, tmp_path)

    @pytest.mark.parametrize("server", [False, True])
    def test_a_value_error_of_the_search_says_why(
        self, tmp_path: Path, server: bool
    ) -> None:
        """An index of another model raises one, and it read as a half-typed filter."""
        reason = "The index holds 384-dimension vectors but the query has 768."
        session, remote = with_server(), FakeRemote()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(server)
            view = window.search_view
            shown = "remote" if server else "alpha"
            await typed(window, shown, shown)

            def broken(_query: str, _limit: int | None = None) -> list[Match]:
                raise ValueError(reason)

            reader: Any = remote if server else session
            setattr(reader, "find" if server else "search", broken)
            # A filter that reads well leaves the error to the search.
            await view.search_now(f"{shown} under:/src/")
            assert view.results == []
            await user.should_see(f"The search failed: {reason}", marker="no-results")
            await user.should_see(f"The search failed: {reason}", marker="status")

        simulate(session, test, tmp_path, connect=lambda: remote)

    def test_a_half_typed_filter_asks_the_server_nothing(self, tmp_path: Path) -> None:
        """The refusal of the server took the place of the results."""
        remote = FakeRemote()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(True)
            view = window.search_view
            await typed(window, "remote", "remote")
            asked = list(remote.found)
            await view.search_now("remote under:/*")
            assert remote.found == asked
            assert labels(window) == ["remote"]
            assert "failed" not in window.status.text

        simulate(with_server(), test, tmp_path, connect=lambda: remote)

    def test_a_search_of_the_tree_before_that_fails_says_nothing(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        searches, fails = threading.Event(), threading.Event()

        def search_(query: str, limit: int = 5) -> list[Match]:
            searches.set()
            assert fails.wait(5)
            raise RuntimeError("no daemon")

        session.search = search_  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            older = asyncio.create_task(view.search_now("alpha"))
            await until(searches.is_set)
            # Another tree opens meanwhile, as open_tree() tells the view.
            view.forget(tree=True)
            window.show_found("Opening")
            fails.set()
            await older
            # The box says nothing until the index of the new tree is open.
            await user.should_not_see(marker="no-results")
            assert view.empty_box.visible
            assert not list(view.empty_box)
            assert window.status.text == "Opening"

        simulate(session, test, tmp_path)


class TestTheEmptyQuery:
    def test_it_shows_the_queries_searched_last_and_the_trees(
        self, tmp_path: Path
    ) -> None:
        kept = tmp_path / "kept"
        gui_state.save(
            tmp_path / STATE,
            gui_state.State(queries=["lang:python bet", "alpha"], trees=[str(kept)]),
        )
        settings = Settings(watch_trees=(str(kept), "/tree"))

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            assert view.empty_shown
            await user.should_see("lang:python bet", marker="recent-query")
            await user.should_see("open", marker="empty-tree")
            await user.should_see("watched", marker="empty-tree")
            await user.should_see("Type to search", marker="preview")
            trees = user.find(marker="empty-tree").elements
            assert [b.enabled for b in sorted(trees, key=lambda b: b.id)] == [
                False,
                True,
            ]

        simulate(FakeSession(settings=settings), test, tmp_path)

    def test_a_query_searched_before_searches_again_with_its_chips(
        self, tmp_path: Path
    ) -> None:
        gui_state.save(tmp_path / STATE, gui_state.State(queries=["lang:python bet"]))

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            user.find(marker="recent-query").click()
            for _ in range(50):
                if labels(window) == ["beta"]:
                    break
                await asyncio.sleep(0.02)
            assert view.words == ["lang:python"]
            assert view.query.value == "bet"
            # The same query with the text in the field searches at once.
            view.show_results([], [], scored=False)
            await view.use_query("lang:python bet")
            assert labels(window) == ["beta"]

        simulate(FakeSession(), test, tmp_path)

    def test_a_first_window_says_where_its_queries_show(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await user.should_see("The queries you search show here.")

        simulate(FakeSession(), test, tmp_path)

    def test_a_tree_of_the_list_opens(self, tmp_path: Path) -> None:
        other = tmp_path / "other"
        other.mkdir()
        gui_state.save(tmp_path / STATE, gui_state.State(trees=[str(other)]))
        made: list[Path] = []

        def open_session(tree: Path) -> FakeSession:
            made.append(tree)
            session = FakeSession()
            session.path = tree
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            # The tree open now cannot be clicked, so the click opens the other.
            user.find(marker="empty-tree").click()
            for _ in range(50):
                if made:
                    break
                await asyncio.sleep(0.02)
            assert made == [other]

        simulate(FakeSession(), test, tmp_path, open_session=open_session)

    def test_the_server_side_asks_for_words(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(True)
            await until(lambda: window.status.text == "")
            await user.should_see("Type to search", marker="preview")
            assert window.search_view.empty_shown

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_the_count_is_the_stored_count(self, tmp_path: Path) -> None:
        session = FakeSession()

        def listed(query: str = "") -> list[Chunk]:
            raise AssertionError("An empty query lists no chunk.")

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            session.chunks = listed
            await window.search_view.search_now("")
            await user.should_see("2 chunks", marker="status")

        simulate(session, test, tmp_path)

    def test_each_side_keeps_its_queries_and_the_server_lists_no_tree(
        self, tmp_path: Path
    ) -> None:
        gui_state.save(
            tmp_path / STATE,
            gui_state.State(queries=["local one"], remote_queries=["server one"]),
        )

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await user.should_see("local one", marker="recent-query")
            await user.should_see(marker="empty-tree")
            with user:
                window.set_remote(True)
            for _ in range(50):
                if window.queries == ["server one"] and window.search_view.empty_shown:
                    break
                await asyncio.sleep(0.02)
            await user.should_see("server one", marker="recent-query")
            await user.should_not_see("local one", marker="recent-query")
            await user.should_not_see(marker="empty-tree")
            window.search_view.query.set_value("rem")
            window.search_view.keep_query()
            saved = gui_state.load(tmp_path / STATE)
            assert saved.remote_queries == ["rem", "server one"]
            assert saved.queries == ["local one"]

        simulate(with_server(), test, tmp_path, connect=FakeRemote)


class TestRecentQueries:
    def test_a_query_whose_result_is_used_is_kept_newest_first(
        self, tmp_path: Path
    ) -> None:
        gui_state.save(
            tmp_path / STATE,
            gui_state.State(queries=[f"q{n}" for n in range(8)]),
        )

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            view.add_chip("lang:python")
            await typed(window, "bet", "beta")
            press(user, "o")
            press(user, "y")
            queries = gui_state.load(tmp_path / STATE).queries
            assert queries[0] == "lang:python bet"
            assert len(queries) == search.RECENT_QUERIES
            assert queries.count("lang:python bet") == 1

        simulate(FakeSession(), test, tmp_path)

    def test_a_click_that_opens_keeps_the_query_and_an_empty_one_is_not_kept(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            view.query.set_value("")
            view.keep_query()
            assert window.queries == []
            view.query.set_value("a")
            user.find(marker="result-1").click()
            assert window.queries == ["a"]

        simulate(FakeSession(), test, tmp_path)


class TestTheSwitch:
    def test_a_click_on_the_side_read_already_keeps_the_chat(
        self, tmp_path: Path
    ) -> None:
        """A click on the side the window read started the chat again."""

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.chat_view._title = "a chat in progress"
            user.find(marker="side-local").click()
            assert window.chat_view._title == "a chat in progress"
            user.find(marker="side-server").click()
            assert window.remote_on
            window.chat_view._title = "a chat of the server"
            user.find(marker="side-server").click()
            assert window.chat_view._title == "a chat of the server"

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_the_server_half_names_the_host_of_the_server(self) -> None:
        from ish.interfaces.vocabulary import server_name

        assert server_name("https://ish.example.com/mcp") == "ish.example.com"
        assert server_name("ish.example.com") == "ish.example.com"

    def test_the_button_of_the_status_line_changes_the_side_from_every_view(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("chat")
            assert window.side_button.props["icon"] == "computer"
            user.find(marker="remote").click()
            assert window.remote_on
            assert window.side_button.props["icon"] == "dns"
            assert "ish-server" in window.side_button.classes
            assert window.side_tip.text.startswith("Reading docs.example.invalid")
            user.find(marker="remote").click()
            assert not window.remote_on
            assert "ish-local" in window.side_button.classes

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_the_side_of_the_server_answers_from_it(self, tmp_path: Path) -> None:
        server = FakeRemote()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            user.find(marker="side-server").click()
            await typed(window, "rem", "remote")
            # The facets read the types the server gives.
            await user.should_see("Docs 1", marker="facet-doc")
            await user.should_see("1 result")

        simulate(with_server(), test, tmp_path, connect=lambda: server)
