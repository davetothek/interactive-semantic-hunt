"""Test the command palette of ``ish gui`` through NiceGUI's simulated user.

``ctrl+k`` opens one field for every action. A word finds an action when
it starts a word of it, ``>`` keeps the commands and ``@`` the trees, and
each action runs the function the window already uses for it.
"""

from pathlib import Path
from typing import Any

from nicegui import ui
from nicegui.testing.user import User
from nicegui.testing.user_interaction import UserInteraction

from ish.interfaces.gui import app, palette
from ish.interfaces.gui import state as gui_state
from ish.interfaces.gui.home import REVEAL_SCRIPT, SETUP, dialog_open
from ish.interfaces.gui.palette import COMMANDS, RECENT, TREES, Action
from ish.settings import Settings
from tests.unit.interfaces.gui.test_app import (
    FakeRemote,
    FakeSession,
    chunk,
    ready,
    simulate,
    with_server,
)
from tests.unit.interfaces.gui.test_search import press, until

STATE = Path("state") / "gui.json"


def action(title: str, group: str = COMMANDS, **kw: Any) -> Action:
    return Action(group, title, lambda: None, "bolt", **kw)


def ctrl_k(user: User, window: app.Window) -> None:
    """Send the event that ``ctrl+k`` of the page sends."""
    layout = window.palette.dialog.client.layout
    UserInteraction(user, {layout}, None).trigger(palette.OPEN_EVENT)


def field_key(user: User, **key: Any) -> None:
    """Send a key of the field, as the browser decides on it."""
    user.find(marker="palette-field").trigger("keydown", key)


def titles(window: app.Window) -> list[str]:
    return [a.title for a in window.palette.shown]


def marked(window: app.Window) -> str:
    view = window.palette
    return view.shown[view.selected].title


def with_trees(tmp_path: Path, *names: str, queries: tuple[str, ...] = ()) -> None:
    """Keep the trees *names* under *tmp_path*, and *queries*, as opened last."""
    trees = []
    for name in names:
        (tmp_path / name).mkdir()
        trees.append(str(tmp_path / name))
    gui_state.save(
        tmp_path / STATE, gui_state.State(trees=trees, queries=list(queries))
    )


class TestMatching:
    def test_a_word_finds_an_action_when_it_starts_a_word_of_the_title(
        self,
    ) -> None:
        refresh = action("Refresh this tree")
        assert palette.matched("tree", refresh) == ([(13, 17)], 0)
        assert palette.matched("re th", refresh) == ([(0, 2), (8, 10)], 0)
        assert palette.matched("ree", refresh) is None

    def test_a_word_of_the_detail_the_group_or_more_words_finds_it_too(
        self,
    ) -> None:
        tree = action("firmware", TREES, detail="This machine · ~/src")
        assert palette.matched("machine", tree) == ([], 1)
        assert palette.matched("open fir", tree) == ([(0, 3)], 1)
        assert palette.matched("index", action("Refresh", words="index")) == ([], 1)
        assert palette.matched("zzz", tree) is None

    def test_a_name_with_dashes_has_a_word_for_each_part(self) -> None:
        tree = action("interactive-semantic-hunt", TREES)
        assert palette.matched("sem", tree) == ([(12, 15)], 0)
        assert palette.matched("Hunt", tree) == ([(21, 25)], 0)

    def test_a_run_of_digits_is_a_word_so_a_version_finds_its_name(self) -> None:
        tree = action("v1.2.3", TREES)
        assert palette.matched("1.2", tree) == ([(1, 2), (3, 4)], 0)
        assert palette.matched("v1", tree) == ([(0, 1), (1, 2)], 0)
        assert palette.matched("12", tree) is None

    def test_case_and_accents_do_not_count(self) -> None:
        assert palette.matched("cafe", action("Café notes")) == ([(0, 4)], 0)
        assert palette.matched("CAFÉ", action("cafe notes")) == ([(0, 4)], 0)
        assert palette.matched("strasse", action("Straße")) == ([(0, 6)], 0)
        assert palette.matched("strass", action("Straße")) == ([(0, 5)], 0)
        assert palette.matched("München", action("muenchen")) is None

    def test_a_mark_holds_the_accent_of_a_decomposed_letter(self) -> None:
        """A bold that ended after the e of a decomposed é split one letter."""
        title = "cafe\u0301 notes"
        assert palette.matched("cafe", action(title)) == ([(0, 5)], 0)
        assert palette.marked_html(title, [(0, 5)]) == "<b>cafe\u0301</b> notes"
        assert palette.marks_after("e\u0301\u0323x", 1) == 3
        assert palette.marks_after("ab", 2) == 2

    def test_a_mark_lands_on_the_characters_of_the_title(self) -> None:
        """A folded title is longer than the title, so a span must map back."""
        tree = action("İstanbul-docs", TREES)
        ((span,), outside) = palette.matched("docs", tree) or ([], -1)
        assert (span, outside) == ((9, 13), 0)
        assert palette.marked_html(tree.title, [span]) == "İstanbul-<b>docs</b>"
        assert palette.matched("ist", tree) == ([(0, 3)], 0)
        assert palette.folded("İß") == ("iss", [0, 1, 1])

    def test_a_query_with_no_word_finds_every_action(self) -> None:
        assert palette.matched("", action("New chat")) == ([], 0)
        assert palette.matched("- ", action("New chat")) == ([], 0)

    def test_the_marks_are_bold_and_the_text_is_escaped(self) -> None:
        assert palette.marked_html("a <b> tree", [(6, 10)]) == (
            "a &lt;b&gt; <b>tree</b>"
        )
        assert palette.marked_html("tree", [(0, 2), (1, 3)]) == "<b>tre</b>e"
        assert palette.marked_html("", []) == ""

    def test_a_prefix_keeps_one_group(self) -> None:
        assert palette.split_query(" >refresh") == (COMMANDS, "refresh")
        assert palette.split_query("@core") == (TREES, "core")
        assert palette.split_query("tree") == (None, "tree")

    def test_the_groups_show_in_their_order_and_keep_the_order_inside(
        self,
    ) -> None:
        actions = [
            action("walk the tree", RECENT),
            action("Refresh this tree"),
            action("core", TREES, words="tree"),
            action("Add a tree"),
        ]
        shown = [a.title for a, _spans in palette.found("tree", actions)]
        assert shown == ["core", "Refresh this tree", "Add a tree", "walk the tree"]
        only = [a.title for a, _spans in palette.found(">tree", actions)]
        assert only == ["Refresh this tree", "Add a tree"]
        trees = [a.title for a, _spans in palette.found("@", actions)]
        assert trees == ["core"]

    def test_a_match_in_the_name_comes_before_a_match_in_the_folder(self) -> None:
        actions = [
            action("notes", TREES, detail="This machine · ~/src/docs"),
            action("specs", TREES, detail="This machine · ~/src"),
            action("docs", TREES, detail="This machine · ~/src"),
        ]
        shown = [a.title for a, _spans in palette.found("docs", actions)]
        assert shown == ["docs", "notes"]
        every = [a.title for a, _spans in palette.found("src", actions)]
        assert every == ["notes", "specs", "docs"]

    def test_a_line_escapes_what_it_shows(self) -> None:
        line = palette.row_html(action("<x>", TREES, detail="a & b", server=True), [])
        assert "&lt;x&gt;" in line
        assert "a &amp; b" in line
        assert "ish-palette-server" in line
        assert "ish-palette-name" in line
        query = palette.row_html(action("type:code x", RECENT, code=True), [])
        assert "ish-palette-code" in query
        assert "ish-palette-detail" not in query


class TestOpening:
    def test_ctrl_k_opens_every_action_by_group(self, tmp_path: Path) -> None:
        with_trees(tmp_path, "specs", queries=("walk the tree",))

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            assert window.palette.dialog.value
            shown = window.palette.shown
            assert [a.group for a in shown] == [TREES] * 2 + [COMMANDS] * 10 + [RECENT]
            assert titles(window)[:2] == ["tree", "specs"]
            assert shown[0].detail == "This machine · / · open"
            assert shown[1].detail.startswith("This machine · ")
            assert not shown[1].detail.endswith("· open")
            assert titles(window)[-1] == "walk the tree"
            assert marked(window) == "tree"
            await user.should_see("Open a tree", marker="palette-list")
            await user.should_see("Recent searches", marker="palette-list")

        simulate(FakeSession(), test, tmp_path)

    def test_it_opens_empty_each_time(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            user.find(marker="palette-field").type("theme")
            assert titles(window) == [
                "Use the theme of the system",
                "Use the dark theme",
                "Use the light theme",
            ]
            window.palette.dialog.close()
            ctrl_k(user, window)
            assert window.palette.field.value == ""
            assert len(titles(window)) > 3

        simulate(FakeSession(), test, tmp_path)

    def test_it_opens_over_no_other_dialog_and_not_in_the_setup(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.trees_view.add_tree()
            ctrl_k(user, window)
            assert not window.palette.dialog.value
            window.trees_view.add_dialog.close()
            window.tabs.set_value(SETUP)
            ctrl_k(user, window)
            assert not window.palette.dialog.value

        simulate(FakeSession(), test, tmp_path)

    def test_the_page_takes_ctrl_k_from_every_field(self) -> None:
        script = palette.open_script("ctrl+k")
        assert f'emitEvent("{palette.OPEN_EVENT}")' in script
        assert "event.preventDefault()" in script
        assert "if (!event.ctrlKey || event.metaKey" in script
        # The listener runs before a field, so a field never keeps the key.
        assert "}, true);" in script

    def test_macos_takes_cmd_k_and_leaves_ctrl_k_to_the_kill_line(self) -> None:
        assert palette.open_key("darwin") == "cmd+k"
        assert palette.open_key("linux") == "ctrl+k"
        assert palette.open_key("win32") == "ctrl+k"
        script = palette.open_script("cmd+k")
        assert "if (!event.metaKey || event.ctrlKey" in script

    def test_search_lists_the_key_of_the_palette(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            entry = window.key_bars["search"].buttons["commands"]
            assert entry.visible
            assert [
                label.text
                for label in entry.descendants()
                if isinstance(label, ui.label)
            ] == [palette.OPEN_KEY, "commands"]

        simulate(FakeSession(), test, tmp_path)

    def test_nothing_found_says_so(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            user.find(marker="palette-field").type("zzzz")
            assert titles(window) == []
            await user.should_see("Nothing matches.", marker="palette-none")
            field_key(user, run=True)
            field_key(user, move=1)
            assert window.palette.dialog.value

        simulate(FakeSession(), test, tmp_path)


class TestKeys:
    def test_the_arrows_and_ctrl_n_and_ctrl_p_move_and_stop_at_the_ends(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            user.find(marker="palette-field").type(">theme")
            view = window.palette
            field_key(user, move=1)
            assert view.selected == 1
            field_key(user, move=1)
            field_key(user, move=1)
            assert view.selected == 2
            field_key(user, move=-1)
            field_key(user, move=-1)
            field_key(user, move=-1)
            assert view.selected == 0
            script = palette.FIELD_KEYS_SCRIPT
            for key in ('"ArrowDown"', '"ArrowUp"', '"n"', '"p"', '"Enter"'):
                assert key in script

        simulate(FakeSession(), test, tmp_path)

    def test_the_field_is_a_combobox_that_names_the_marked_option(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            view = window.palette
            props = view.field.props
            assert (props["role"], props["aria-controls"]) == (
                "combobox",
                view.listing.html_id,
            )
            assert props["aria-activedescendant"] == view._rows[0].html_id
            field_key(user, move=1)
            assert props["aria-activedescendant"] == view._rows[1].html_id
            assert view._rows[1].props["aria-selected"] == "true"
            assert view._rows[0].props["aria-selected"] == "false"
            assert view.listing.props["role"] == "listbox"
            assert view.listing.props["tabindex"] == "-1"
            (group, *_rest) = view.listing.default_slot.children
            assert (group.props["role"], group.props["aria-label"]) == (
                "group",
                TREES,
            )
            user.find(marker="palette-field").type("zzzz")
            assert "aria-activedescendant" not in props

        simulate(FakeSession(), test, tmp_path)

    def test_tab_goes_round_the_controls_of_the_palette(self) -> None:
        script = palette.WRAP_SCRIPT
        assert 'event.key !== "Tab"' in script
        assert "first.focus()" in script
        assert "last.focus()" in script

    def test_a_key_of_the_view_behind_does_nothing_while_it_shows(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("a")
            ctrl_k(user, window)
            press(user, "j")
            assert window.search_view.selected == 0
            window.palette.dialog.close()
            press(user, "j")
            assert window.search_view.selected == 1

        simulate(FakeSession(), test, tmp_path)

    def test_enter_runs_the_action_of_the_text_the_browser_sent(
        self, tmp_path: Path
    ) -> None:
        """A fast typist presses Enter before the text of the field arrives."""

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            field_key(user, run=True, text=">status")
            assert not window.palette.dialog.value
            assert window.tabs.value == "trees"

        simulate(FakeSession(), test, tmp_path)

    def test_the_close_button_closes_and_a_click_on_a_line_runs_it(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            user.find(marker="palette-close").click()
            assert not window.palette.dialog.value
            ctrl_k(user, window)
            user.find(marker="palette-field").type(">status")
            user.find(marker="palette-row").click()
            assert window.tabs.value == "trees"
            assert not window.palette.dialog.value

        simulate(FakeSession(), test, tmp_path)

    def test_a_line_out_of_the_list_runs_nothing(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            window.palette.run(99)
            window.palette.select(99)
            assert window.palette.dialog.value
            assert window.palette.selected == 0

        simulate(FakeSession(), test, tmp_path)


async def run_title(user: User, window: app.Window, text: str) -> None:
    """Open the palette, type *text*, and run the marked action."""
    ctrl_k(user, window)
    user.find(marker="palette-field").type(text)
    field_key(user, run=True, text=text)


class TestActions:
    def test_a_tree_opens_through_the_window(self, tmp_path: Path) -> None:
        with_trees(tmp_path, "specs")
        made: list[Path] = []

        def open_session(tree: Path) -> FakeSession:
            made.append(tree)
            session = FakeSession([chunk("other")])
            session.path = tree
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await run_title(user, window, "@specs")
            await until(lambda: made)
            assert made == [tmp_path / "specs"]

        simulate(FakeSession(), test, tmp_path, open_session=open_session)

    def test_a_tree_opens_once_the_refresh_of_the_last_one_stops(
        self, tmp_path: Path
    ) -> None:
        """The palette runs a switch in the slot of the page, under its lock."""
        import threading

        from ish.application.progress import EMBED, Progress
        from tests.unit.interfaces.gui.test_app import THREAD_SECONDS
        from tests.unit.interfaces.gui.test_app import until as waiting

        with_trees(tmp_path, "specs")
        first = FakeSession()
        first.refresh_hold = threading.Event()
        first.steps_after_hold = [Progress(EMBED, done=2, total=2)]

        def open_session(tree: Path) -> FakeSession:
            session = FakeSession([chunk("other")])
            session.path = tree
            return session

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await waiting(lambda: first.refreshing, "No refresh.", THREAD_SECONDS)
            await run_title(user, window, "@specs")
            await waiting(
                lambda: window.status.text == "Stopping the refresh of tree...",
                f"No word of the wait: {window.status.text}",
                THREAD_SECONDS,
            )
            first.refresh_hold.set()
            await waiting(
                lambda: window.session.path == tmp_path / "specs",
                "The tree never opened.",
                THREAD_SECONDS,
            )
            assert first.closed

        try:
            simulate(first, test, tmp_path, open_session=open_session)
        finally:
            first.refresh_hold.set()

    def test_the_server_and_the_switch_go_through_set_remote(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            server = next(a for a in window.palette.shown if a.server)
            assert (server.title, server.detail) == (
                "docs.example.invalid",
                "Team server",
            )
            window.palette.dialog.close()
            await run_title(user, window, "@docs")
            assert window.remote_on
            ctrl_k(user, window)
            server = next(a for a in window.palette.shown if a.server)
            assert server.detail == "Team server · open"
            assert window.palette.shown[0].detail == "This machine · /"
            window.palette.dialog.close()
            await run_title(user, window, ">search this machine")
            assert not window.remote_on
            await run_title(user, window, ">search the server")
            assert window.remote_on

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_the_tree_open_now_reads_this_machine_again_from_the_server(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession(settings=with_server().settings)
        session.path = tmp_path

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(True)
            await run_title(user, window, "@" + tmp_path.name)
            await until(lambda: not window.remote_on)

        simulate(session, test, tmp_path, connect=FakeRemote)

    def test_the_server_line_on_the_server_keeps_the_chat(self, tmp_path: Path) -> None:
        """The server line read the server again, and started a new chat."""

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(True)
            window.chat_view._title = "a chat in progress"
            await run_title(user, window, "@docs")
            assert window.remote_on
            assert window.chat_view._title == "a chat in progress"

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_the_trees_kept_current_show_once_after_the_trees_opened_last(
        self, tmp_path: Path
    ) -> None:
        with_trees(tmp_path, "specs")
        kept = tmp_path / "kept"
        settings = Settings(watch_trees=(str(kept), str(tmp_path / "specs"), "/tree"))

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            trees = [a.title for a in window.palette.shown if a.group == TREES]
            assert trees == ["tree", "specs", "kept"]

        simulate(FakeSession(settings=settings), test, tmp_path)

    def test_the_first_line_shows_the_title_of_its_group(self, tmp_path: Path) -> None:
        """The list scrolled to the first line, and hid the title above it."""

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            view = window.palette
            sent: list[str] = []
            view.listing.client.run_javascript = lambda code, *args, **kwargs: (
                sent.append(code)
            )
            field_key(user, move=1)
            field_key(user, move=-1)
            assert sent == [
                REVEAL_SCRIPT.replace("ID", str(view._rows[1].id)),
                palette.TOP_SCRIPT.replace("ID", str(view.listing.id)),
            ]

        simulate(FakeSession(), test, tmp_path)

    def test_a_window_with_no_server_offers_none(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            assert not any(a.server for a in window.palette.shown)
            assert "Search the server" not in titles(window)

        simulate(FakeSession(), test, tmp_path)

    def test_on_the_server_refresh_says_it_reads_the_status_again(
        self, tmp_path: Path
    ) -> None:
        """The index of a server is the server's to refresh."""
        session = with_server()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with user:
                window.set_remote(True)
            # The switch reads the status of the server once on its own.
            await until(
                lambda: (
                    (shown := window._fresh_shown) is not None
                    and shown.label == "On the server"
                )
            )
            ctrl_k(user, window)
            assert "Refresh this tree" not in titles(window)
            assert "Read the status of the server again" in titles(window)
            window.palette.dialog.close()
            read: list[str] = []
            remote = window.remote
            assert remote is not None
            remote.read = lambda tool, _arguments: read.append(tool) or "status"
            await run_title(user, window, ">status of the server again")
            await until(lambda: read == ["index_status"])
            assert session.indexed == 0

        simulate(session, test, tmp_path, connect=FakeRemote)

    def test_refresh_runs_the_refresh_of_the_window(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await run_title(user, window, ">refresh")
            await until(lambda: session.indexed == 1)

        simulate(session, test, tmp_path)

    def test_add_a_tree_asks_for_its_path_and_keeps_the_focus(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            assert "no-refocus" not in window.palette.dialog.props
            user.find(marker="palette-field").type(">add")
            field_key(user, run=True)
            assert window.trees_view.add_dialog.value
            # The dialog of the path takes the focus, so the palette gives none back.
            assert "no-refocus" in window.palette.dialog.props
            window.trees_view.add_dialog.close()
            ctrl_k(user, window)
            assert "no-refocus" not in window.palette.dialog.props

        simulate(FakeSession(), test, tmp_path)

    def test_status_shows_the_trees(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await run_title(user, window, ">status")
            assert window.tabs.value == "trees"

        simulate(FakeSession(), test, tmp_path)

    def test_new_chat_shows_chat_and_starts_a_chat_again(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            new = next(a for a in window.palette.shown if a.title == "New chat")
            # ctrl+n moves the mark in the palette, so no key of its line says it.
            assert new.detail == "Also ctrl+n in Chat"
            window.palette.dialog.close()
            chat = window.chat_view
            chat._title = "an old chat"
            focused: list[str] = []
            chat.question.run_method = lambda name, *args: focused.append(name)
            await run_title(user, window, ">new chat")
            assert window.tabs.value == "chat"
            assert chat._title == ""
            assert focused == ["focus"]

        simulate(FakeSession(), test, tmp_path)

    def test_a_theme_is_shown_and_kept(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            ctrl_k(user, window)
            shown = {a.title: a.detail for a in window.palette.shown}
            assert shown["Use the theme of the system"] == "In use"
            assert shown["Use the dark theme"] == ""
            window.palette.dialog.close()
            await run_title(user, window, "dark theme")
            assert window.mode == "dark"
            assert 'gui_theme = "dark"' in (tmp_path / "config.toml").read_text()

        simulate(FakeSession(), test, tmp_path)

    def test_a_recent_search_runs_again_in_search(self, tmp_path: Path) -> None:
        with_trees(tmp_path, queries=("type:code beta", "alpha"))
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("chat")
            ctrl_k(user, window)
            assert titles(window)[-2:] == ["type:code beta", "alpha"]
            assert window.palette.shown[-1].code
            window.palette.dialog.close()
            await run_title(user, window, "type beta")
            await until(lambda: window.search_view.query.value == "beta")
            assert window.tabs.value == "search"
            assert window.search_view.words == ["type:code"]

        simulate(session, test, tmp_path)


class TestOneDialogCheck:
    def test_ctrl_n_of_chat_does_nothing_while_the_palette_shows(
        self, tmp_path: Path
    ) -> None:
        """Search and Chat each asked in a copy of their own. Both ask the home."""

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.tabs.set_value("chat")
            chat = window.chat_view
            chat._title = "kept"
            ctrl_k(user, window)
            user.find(marker="chat-keys").trigger(
                "key",
                {
                    "action": "keydown",
                    "repeat": False,
                    "altKey": False,
                    "ctrlKey": True,
                    "metaKey": False,
                    "shiftKey": False,
                    "key": "n",
                    "code": "KeyN",
                    "location": 0,
                },
            )
            assert chat._title == "kept"
            assert dialog_open(window.palette.dialog.client)
            window.palette.dialog.close()
            assert not dialog_open(window.palette.dialog.client)

        simulate(FakeSession(), test, tmp_path)
