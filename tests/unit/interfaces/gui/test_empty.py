"""Test what each empty screen of ``ish gui`` says, and what it offers next."""

import asyncio
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from nicegui import ui
from nicegui.testing.user import User

from ish.application.answer import Answer
from ish.application.freshness import no_index
from ish.application.ports.chat_store import StoredChat, StoredTurn
from ish.application.ports.language_model import LanguageModelError
from ish.application.progress import EMBED, Progress
from ish.interfaces import setup as setups
from ish.interfaces.conversation import CHAT_HINTS, EXAMPLE_QUESTIONS, RETRY_ASKS
from ish.interfaces.gui import app
from ish.interfaces.gui.trees import REFRESHING_NOW
from ish.interfaces.nothing import EMPTY_INDEX
from ish.settings import Settings
from tests.unit.interfaces.gui.test_app import (
    THREAD_SECONDS,
    FakeRemote,
    FakeSession,
    answered,
    chunk,
    every_chunk,
    labels,
    ready,
    replies,
    sent,
    simulate,
    typed,
    until,
    with_server,
)

MISSING = no_index(Path("/tree"))


def texts(box: Any) -> list[str]:
    """Return each text that shows in *box*, from the top."""
    shown = [e for e in box.descendants() if e.visible]
    return [e.text for e in shown if isinstance(e, ui.label | ui.button) and e.text]


def said(window: app.Window) -> list[str]:
    """Return each text in the box of the results that has no result."""
    view = window.search_view
    assert view.empty_box.visible
    assert not view.listing.visible
    return texts(view.empty_box)


def the(user: User, marker: str) -> Any:
    """Return the one element of *marker* that shows."""
    (element,) = user.find(marker=marker).elements
    return element


async def read_the_server(user: User, window: app.Window) -> None:
    """Read the server, and wait for the search that this starts."""
    before = window.search_view._generation
    with user:
        window.set_remote(True)
    await until(
        lambda: window.search_view._generation > before and not window.status.text,
        "No search ran.",
        THREAD_SECONDS,
    )


class TestNoResult:
    def test_the_reason_stands_in_the_box_and_the_next_step_is_quiet(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("zzz type:code")
            assert said(window) == [
                "No results for zzz with type:code.",
                "Remove type:code to search all.",
            ]
            assert "ish-muted" not in the(user, "no-results").classes
            assert "ish-muted" in the(user, "next-step").classes
            assert window.status.text == "0 results"

        simulate(FakeSession(), test, tmp_path)

    def test_a_wrong_label_to_leave_out_is_named_beside_the_results(
        self, tmp_path: Path
    ) -> None:
        """It leaves out nothing, and the results alone did not show that."""
        session = FakeSession()
        session.offers = {"label:": ["old"]}

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            for query, count in (
                ("alpha label:-nope", "1 result"),
                ("label:-nope", "2 of 2 chunks"),
            ):
                await view.search_now(query)
                assert window.status.text == f"{count}. No label has the name nope."
            window.note = "The index is old."
            await view.search_now("alpha label:-nope")
            assert window.status.text == (
                "1 result. The index is old. No label has the name nope."
            )
            await view.search_now("alpha label:-old")
            assert window.status.text == "1 result. The index is old."

        simulate(session, test, tmp_path)

    def test_a_name_that_no_filter_takes_points_at_tab(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.offers = {"lang:": ["python", "markdown"]}

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            for _ in range(3):
                await window.search_view.search_now("zzz lang:cobol")
            assert said(window) == [
                "No language has the name cobol.",
                "Press Tab after lang: to see the names.",
            ]
            # The names are read once and kept, on the thread of the search.
            assert session.values_read == 1

        simulate(session, test, tmp_path)

    def test_a_label_that_came_later_is_a_known_one(self, tmp_path: Path) -> None:
        """The window stays open while another process refreshes a source."""
        session = FakeSession()
        session.offers = {"label:": ["draft"]}

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("zzz label:clutch")
            assert said(window)[0] == "No label has the name clutch."
            session.offers = {"label:": ["clutch", "draft"]}
            await window.search_view.search_now("zzz label:clutch")
            assert said(window)[0] == "No results for zzz with label:clutch."

        simulate(session, test, tmp_path)

    def test_a_new_tree_reads_its_names_again(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            view = window.search_view
            await view.search_now("zzz lang:cobol")
            view.forget(tree=True)
            await view.search_now("zzz lang:cobol")
            assert session.values_read == 2

        simulate(session, test, tmp_path)

    def test_an_index_with_no_chunk_says_so(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            assert said(window) == [EMPTY_INDEX]
            await window.search_view.search_now("zzz")
            assert said(window) == [EMPTY_INDEX]

        simulate(FakeSession(chunks=[]), test, tmp_path)

    def test_a_folder_that_the_index_leaves_out_says_why(self, tmp_path: Path) -> None:
        session = FakeSession(chunks=[])
        session.outside = "The index of /tree holds nothing of /tree/gen."

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            assert said(window) == [session.outside]
            await window.search_view.search_now("zzz")
            assert said(window) == [session.outside]

        simulate(session, test, tmp_path)

    def test_a_server_is_asked_for_no_name(self, tmp_path: Path) -> None:
        session, remote = with_server(), FakeRemote()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await read_the_server(user, window)
            await window.search_view.search_now("zzz lang:cobol")
            assert said(window)[0] == "No results for zzz with lang:cobol."
            assert session.values_read == 0

        simulate(session, test, tmp_path, connect=lambda: remote)

    def test_a_server_asks_for_a_word_beside_a_filter(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await read_the_server(user, window)
            await window.search_view.search_now("type:doc")
            assert said(window) == [
                "The server lists nothing for a filter alone.",
                "Type a word to search for.",
            ]

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_a_tree_that_opens_shows_nothing_yet(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            window.search_view.forget(tree=True)
            assert said(window) == []

        simulate(FakeSession(), test, tmp_path)


class TestAHalfTypedFilter:
    def test_it_keeps_the_results_and_runs_no_search(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.offers = {"type:": ["code", "doc"]}

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            asked = list(session.searched)
            for half in ("a type:", "a type:co"):
                await window.search_view.search_now(half)
                assert labels(window) == ["alpha", "beta"]
                assert session.searched == asked
            await window.search_view.search_now("a type:code")
            assert session.searched == [*asked, "a"]

        simulate(session, test, tmp_path)

    def test_a_search_that_still_runs_shows_its_answer(self, tmp_path: Path) -> None:
        """The key ended the search, and the answer of an older query stayed."""
        session = FakeSession()
        find, begun, go_on = session.search, threading.Event(), threading.Event()

        def slow(query: str, limit: int = 5) -> Any:
            if query == "beta":
                begun.set()
                assert go_on.wait(THREAD_SECONDS)
            return find(query, limit)

        session.search = slow  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            view.query.set_value("beta")
            await until(begun.is_set, "No search.", THREAD_SECONDS)
            view.query.set_value("beta type:")
            await asyncio.sleep(0)
            go_on.set()
            await until(lambda: labels(window) == ["beta"], "Older.", THREAD_SECONDS)
            assert window.status.text == "1 result"

        simulate(session, test, tmp_path)

    def test_a_folder_needs_no_slash_at_its_end(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.offers = {"under:": ["/docs/", "/src/"]}

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            await window.search_view.search_now("a under:/docs")
            assert labels(window) == []
            assert said(window)[0] == "No results for a with under:/docs."

        simulate(session, test, tmp_path)

    def test_the_other_side_keeps_no_answer_of_this_one(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            view.query.set_value("a type:")
            await asyncio.sleep(0.05)
            assert labels(window) == ["alpha", "beta"]
            with user:
                window.set_remote(True)
            await until(lambda: labels(window) == [], "Local.", THREAD_SECONDS)

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_with_no_answer_on_the_screen_it_searches(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            window.search_view.forget(tree=True)
            await window.search_view.search_now("zzz type:")
            assert said(window)

        simulate(session, test, tmp_path)

    def test_a_chip_is_a_word_that_ended(self, tmp_path: Path) -> None:
        """A space lifts a filter word into a chip, so nobody types on it."""
        session = FakeSession()
        session.offers = {"type:": ["code", "doc"]}

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            window.search_view.add_chip("type:co")
            await window.search_view.search_now("")
            assert said(window)[0] == "No type has the name co."

        simulate(session, test, tmp_path)


class TestATreeWithNoIndex:
    def test_the_box_says_so_at_once_and_after_each_query(self, tmp_path: Path) -> None:
        session = FakeSession(stored=False)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            assert said(window) == [MISSING, "Index this tree"]
            for query in ("zzz", "", "type:code"):
                await window.search_view.search_now(query)
                assert said(window) == [MISSING, "Index this tree"]
                assert window.status.text == MISSING
            # No search of nothing asks the embedder.
            assert session.searched == []

        simulate(session, test, tmp_path)

    @pytest.mark.parametrize("view", ["search", "chat"])
    def test_the_button_builds_the_index_and_shows_its_progress(
        self, tmp_path: Path, view: str
    ) -> None:
        session = FakeSession(stored=False)
        runs, ends = threading.Event(), threading.Event()
        index = session.index

        def slow(on_progress: Any = None, *, wait: bool = True) -> int:
            on_progress(Progress(EMBED, done=1, total=4))
            runs.set()
            assert ends.wait(THREAD_SECONDS)
            return index(on_progress, wait=wait)

        session.index = slow  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value(view)
            await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            user.find(marker=f"index-tree-{view}").click()
            await until(
                lambda: any("1 of 4" in t for t in texts(window.anchor.client.layout)),
                "No step showed.",
                THREAD_SECONDS,
            )
            bar = the(user, f"index-bar-{view}")
            assert (bar.visible, bar.value) == (True, 0.25)
            await user.should_not_see(marker=f"index-tree-{view}")
            assert "1 of 4" in the(user, f"index-step-{view}").text
            ends.set()
            await until(lambda: not window.missing, "No index.", THREAD_SECONDS)
            await user.should_not_see(marker=f"index-tree-{view}")
            assert session.indexed == 1
            # Search and Chat then show what they show for any tree.
            await until(
                lambda: window.search_view.empty_shown, "No list.", THREAD_SECONDS
            )
            assert texts(window.chat_view.hello)[0] == "Ask about tree"

        simulate(session, test, tmp_path)

    def test_a_build_that_fails_says_why_beside_the_button(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession(stored=False, fail_index="disk full")

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            user.find(marker="index-tree-search").click()
            why = "Error building the index: disk full"
            await until(lambda: why in said(window), "No reason.", THREAD_SECONDS)
            assert said(window) == [MISSING, "Index this tree", why]
            assert "ish-level-fail" in the(user, "index-failed-search").classes

        simulate(session, test, tmp_path)

    def test_a_build_beside_another_refresh_says_so(self, tmp_path: Path) -> None:
        session = FakeSession(stored=False)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            with session.refresh_pending():
                user.find(marker="index-tree-search").click()
                await until(
                    lambda: REFRESHING_NOW in said(window), "Silent.", THREAD_SECONDS
                )

        simulate(session, test, tmp_path)

    def test_a_build_that_waits_for_another_program_goes_on(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession(stored=False)
        session.other = threading.Event()

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await until(lambda: not session.refreshing, "Never ended.", THREAD_SECONDS)
            user.find(marker="index-tree-search").click()
            await until(lambda: session.looks > 0, "No look.", THREAD_SECONDS)
            assert session.other is not None
            session.other.set()
            assert said(window)[0] == MISSING

        simulate(session, test, tmp_path)

    def test_an_index_that_another_program_builds_is_found(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession(stored=False)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            session._stored = True
            await window.search_view.search_now("a")
            assert labels(window) == ["alpha", "beta"]
            assert window.missing == ""

        simulate(session, test, tmp_path)

    def test_a_server_offers_no_build(self, tmp_path: Path) -> None:
        session = FakeSession(
            stored=False, settings=Settings(remote="https://docs.example.invalid/mcp")
        )

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await read_the_server(user, window)
            await window.search_view.search_now("zzz")
            assert said(window) == ["No results for zzz."]
            await user.should_not_see(marker="index-tree-search")
            window.tabs.set_value("chat")
            await user.should_not_see(marker="index-tree-chat")
            await user.should_see("Ask about docs.example.invalid")
            with user:
                window.set_remote(False)
            await user.should_see(marker="index-tree-chat")

        simulate(session, test, tmp_path, connect=FakeRemote)

    def test_enter_on_the_empty_list_starts_nothing(self, tmp_path: Path) -> None:
        session = FakeSession(stored=False)

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            user.find(marker="query").trigger("keydown.enter", {"altKey": False})
            await asyncio.sleep(0.05)
            assert session.indexed == 0

        simulate(session, test, tmp_path)

    def test_an_index_that_does_not_open_says_why_in_the_box(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()

        def broken(query: str = "") -> list[Any]:
            raise RuntimeError("disk full")

        session.chunks = broken  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await user.should_see("Cannot read the index: disk full", marker="status")
            assert said(window) == ["Cannot read the index: disk full"]
            assert "ish-level-fail" in the(user, "no-results").classes

        simulate(session, test, tmp_path)


class TestASearchThatFailed:
    def test_the_box_offers_the_same_search_again(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            session._fail_search = "no daemon"
            await typed(window, "alph")
            await until(view.empty_box.descendants, "No box.", THREAD_SECONDS)
            assert said(window) == ["The search failed: no daemon", "Try again"]
            assert view.preview.content == ""
            session._fail_search = ""
            user.find(marker="try-again-search").click()
            await until(lambda: labels(window) == ["alpha"], "No try.", THREAD_SECONDS)

        simulate(session, test, tmp_path)

    def test_the_button_works_beside_a_filter_word_half_typed(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            view = window.search_view
            session._fail_search = "no daemon"
            view.query.set_value("beta type:")
            await until(lambda: view.empty_box.visible, "No box.", THREAD_SECONDS)
            assert said(window) == ["The search failed: no daemon", "Try again"]
            session._fail_search = ""
            user.find(marker="try-again-search").click()
            await until(lambda: labels(window) == ["beta"], "No try.", THREAD_SECONDS)

        simulate(session, test, tmp_path)


class TestTheCounts:
    def test_one_result_has_the_noun_of_one(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await window.search_view.search_now("alpha")
            assert window.status.text == "1 result"
            assert window.search_view.count.text.startswith("1 result · ")

        simulate(FakeSession([chunk("alpha")]), test, tmp_path)

    def test_a_server_counts_with_the_noun_too(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await read_the_server(user, window)
            await window.search_view.search_now("remote")
            assert window.status.text == "1 result"

        simulate(with_server(), test, tmp_path, connect=FakeRemote)

    def test_a_server_says_which_words_of_a_wordbook_it_added(
        self, tmp_path: Path
    ) -> None:
        server = FakeRemote()
        server.also = "Also searched: seal failure."

        async def test(user: User, window: app.Window) -> None:
            await ready(window)
            await read_the_server(user, window)
            await window.search_view.search_now("remote")
            assert window.status.text == "1 result. Also searched: seal failure."

        simulate(with_server(), test, tmp_path, connect=lambda: server)


class TestAnEmptyChat:
    def test_it_says_what_it_reads_and_offers_three_questions(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        session.answer = answered([chunk("alpha")])

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            view = window.chat_view
            shown = ["Ask about tree", *CHAT_HINTS, *EXAMPLE_QUESTIONS]
            assert texts(view.hello) == shown
            buttons = user.find(marker="example").elements
            first = min(buttons, key=lambda b: b.id)
            with user:
                first.run_method = lambda *_: None
                user.find(EXAMPLE_QUESTIONS[0]).click()
            # An example fills the field. The person sends it.
            assert view.question.value == EXAMPLE_QUESTIONS[0]
            assert session.asked == []
            await view.ask()
            assert session.asked == [EXAMPLE_QUESTIONS[0]]
            await user.should_not_see("Ask about tree")
            with user:
                view.start_chat()
            assert texts(view.hello) == shown

        simulate(session, test, tmp_path)

    def test_a_kept_chat_takes_its_place(self, tmp_path: Path) -> None:
        turn = StoredTurn("why?", "It resets.", "It resets.")
        kept = StoredChat("one", "/tree", 0.0, 0.0, (turn,))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            with user:
                window.chat_view.resume(kept)
            assert "Ask about tree" not in texts(window.chat_view.hello)

        simulate(FakeSession(), test, tmp_path)

    def test_a_tree_that_loses_its_index_keeps_the_chat(self, tmp_path: Path) -> None:
        turn = StoredTurn("why?", "It resets.", "It resets.")
        kept = StoredChat("one", "/tree", 0.0, 0.0, (turn,))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            with user:
                window.chat_view.resume(kept)
                window.show_missing(MISSING)
            assert window.chat_view.messages.visible
            assert MISSING not in texts(window.chat_view.hello)

        simulate(FakeSession(), test, tmp_path)

    def test_a_tree_with_no_index_offers_to_build_it(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            assert texts(window.chat_view.hello) == [MISSING, "Index this tree"]

        simulate(FakeSession(stored=False), test, tmp_path)


class TestAFailedAnswer:
    def failing(self, *failures: Exception | None, **settings: Any) -> FakeSession:
        session = FakeSession(settings=Settings(**settings))
        answer = answered([chunk("alpha")])
        left = list(failures)

        def ask(question: str, **kwargs: Any) -> Answer:
            failure = left.pop(0)
            if failure is not None:
                raise failure
            return answer(question, **kwargs)

        session.answer = ask
        return session

    def test_it_ends_with_a_button_that_asks_again(self, tmp_path: Path) -> None:
        session = self.failing(RuntimeError("timeout"), None)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            await sent(window, "why?")
            assert "The question failed: timeout" in replies(user)[0]
            assert "ish-level-fail" in the(user, "reply").classes
            assert texts(the(user, "way-on")) == [RETRY_ASKS, "Try again"]
            user.find(marker="try-again-chat").click()
            await until(
                lambda: any("chip" in r for r in replies(user)),
                "No answer.",
                THREAD_SECONDS,
            )
            assert session.asked == ["why?", "why?"]
            assert len(replies(user)) == 1
            await user.should_not_see(marker="way-on")

        simulate(session, test, tmp_path)

    def test_the_next_question_takes_the_button_away(self, tmp_path: Path) -> None:
        session = self.failing(RuntimeError("timeout"), None)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            await sent(window, "why?")
            await sent(window, "who?")
            assert len(replies(user)) == 2
            await user.should_not_see(marker="way-on")

        simulate(session, test, tmp_path)

    def test_after_a_failed_edit_the_button_asks_the_edited_question(
        self, tmp_path: Path
    ) -> None:
        """The button asked the question before the edit, and replaced its answer."""
        session = self.failing(None, RuntimeError("timeout"), None)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            view = window.chat_view
            await sent(window, "first question")
            with user:
                await sent(window, "/edit")
            await sent(window, "edited question")
            assert texts(the(user, "way-on")) == [RETRY_ASKS, "Try again"]
            user.find(marker="try-again-chat").click()
            await until(lambda: len(replies(user)) == 1, "No answer.", THREAD_SECONDS)
            assert session.asked == [
                "first question",
                "edited question",
                "edited question",
            ]
            assert the(user, "asked").text == "edited question"
            assert view.conversation is not None
            turns = view.conversation.chat.turns
            assert [turn.question for turn in turns] == ["edited question"]
            await user.should_not_see(marker="way-on")

        simulate(session, test, tmp_path)

    def test_with_no_model_set_it_opens_the_step_that_sets_one(
        self, tmp_path: Path
    ) -> None:
        session = self.failing(LanguageModelError("No language model is set."))
        step = setups.Step(
            "answers",
            "Answers",
            "Which model answers?",
            lambda _s: setups.Standing(False, "No language model is set."),
            lambda _s: [setups.Choice("none", "No answers")],
            lambda _s, _c, _t: [],
        )

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            await sent(window, "why?")
            assert "allowed_language_models" in replies(user)[0]
            assert texts(the(user, "way-on")) == ["Choose a model"]
            user.find(marker="choose-model").click()
            assert window.tabs.value == "setup"
            await user.should_see(marker="step-choice-answers")
            window.close_setup()
            assert window.tabs.value == "chat"

        simulate(session, test, tmp_path, setup_steps=[step])

    @pytest.mark.parametrize("remote", [False, True])
    def test_the_model_that_the_step_sets_answers_at_once(
        self, remote: bool, tmp_path: Path
    ) -> None:
        """The session kept its settings, so the same failure came again."""
        written: dict[str, Any] = {}
        there = FakeRemote()
        session = with_server()
        # An option of the start of the window stays.
        session.settings = replace(session.settings, limit=7)
        asked = there if remote else session
        answer = answered([chunk("alpha")])

        def ask(question: str, **kwargs: Any) -> Answer:
            if not asked.settings.language_model:
                raise LanguageModelError("No language model is set.")
            return answer(question, **kwargs)

        asked.ask = ask  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            if remote:
                await read_the_server(user, window)
            window.tabs.set_value("chat")
            await ready(window)
            await sent(window, "why?")
            user.find(marker="choose-model").click()
            await user.should_see(marker="step-apply-answers")
            user.find(marker="step-apply-answers").click()
            await until(lambda: bool(written), "Not applied.", THREAD_SECONDS)
            await until(
                lambda: texts(the(user, "way-on")) == [RETRY_ASKS, "Try again"],
                "No way on.",
                THREAD_SECONDS,
            )
            for each in (window.session, asked):
                assert each.settings.language_model == "claude-cli"
                assert each.settings.allowed_language_models == ("claude-cli",)
            assert window.session.settings.limit == 7
            assert asked.settings.remote == "https://docs.example.invalid/mcp"
            window.close_setup()
            user.find(marker="try-again-chat").click()
            await until(
                lambda: len(window.chat_view.turns) == 1, "No answer.", THREAD_SECONDS
            )
            await user.should_not_see(marker="way-on")

        simulate(
            session,
            test,
            tmp_path,
            connect=lambda: there,
            setup_steps=[self.answers(written)],
            load=lambda: Settings(limit=3, **written),
        )

    def test_a_step_that_sets_no_model_leaves_the_way_on(self, tmp_path: Path) -> None:
        session = self.failing(LanguageModelError("No language model is set."))
        written: dict[str, Any] = {}

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            await sent(window, "why?")
            with user:
                step = self.answers(written)
                none = setups.Choice("none", "No answers")
                await window.setup_view.take_step(step, none, "", Settings())
            assert written == {"language_model": ""}
            assert texts(the(user, "way-on")) == ["Choose a model"]

        simulate(session, test, tmp_path, load=lambda: Settings(**written))

    def test_a_question_that_was_answered_later_gets_no_way_on(
        self, tmp_path: Path
    ) -> None:
        session = self.failing(LanguageModelError("No language model is set."), None)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            await sent(window, "why?")
            await sent(window, "how?")
            with user:
                window.use_model(Settings(language_model="claude-cli"))
            await user.should_not_see(marker="way-on")
            assert len(window.chat_view.turns) == 1

        simulate(session, test, tmp_path)

    def test_the_setup_reads_the_settings_of_the_tree_that_shows(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(app, "_load_settings", lambda path: path)
        other = FakeSession()
        other.path = Path("/other")

        async def test(user: User, window: app.Window) -> None:
            assert window.setup_view._load() == window.session.path
            window.session = other
            assert window.setup_view._load() == Path("/other")

        simulate(FakeSession(), test, tmp_path, load=None)

    def test_another_step_changes_no_model(self, tmp_path: Path) -> None:
        """The start of the window can name a model that no config file names."""
        session = FakeSession(settings=Settings(language_model="ollama"))
        written: dict[str, Any] = {}

        async def test(user: User, window: app.Window) -> None:
            step = replace(self.answers(written), name="server")
            with user:
                choice = setups.Choice("claude-cli", "claude")
                await window.setup_view.take_step(step, choice, "", Settings())
            assert written
            assert window.session.settings.language_model == "ollama"

        simulate(session, test, tmp_path, load=lambda: Settings(**written))

    def answers(self, written: dict[str, Any]) -> setups.Step:
        """Return the step of the model, which writes to *written*."""

        def apply(_settings: Any, choice: setups.Choice, _typed: str) -> list[str]:
            if choice.value == "none":
                written["language_model"] = ""
            else:
                written["language_model"] = choice.value
                written["allowed_language_models"] = (choice.value,)
            return ["Done."]

        return setups.Step(
            "answers",
            "Answers",
            "Which model answers?",
            lambda s: setups.Standing(bool(s.language_model), "The model."),
            lambda _s: [setups.Choice("claude-cli", "claude", recommended=True)],
            apply,
        )

    def test_with_a_model_set_it_names_no_setting(self, tmp_path: Path) -> None:
        session = self.failing(
            LanguageModelError("claude is not installed."), language_model="claude-cli"
        )

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            await sent(window, "why?")
            assert "claude is not installed." in replies(user)[0]
            assert "allowed_language_models" not in replies(user)[0]
            assert texts(the(user, "way-on")) == [RETRY_ASKS, "Try again"]

        simulate(session, test, tmp_path)

    def test_a_question_that_asked_no_model_has_no_way_on(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            await sent(window, "why?")
            await user.should_not_see(marker="way-on")

        simulate(FakeSession(stored=False), test, tmp_path)


class TestTheClosestSources:
    def test_they_stand_under_a_heading_with_no_number(self, tmp_path: Path) -> None:
        session = FakeSession()
        near = (chunk("near"), chunk("far", 9))
        session.answer = lambda _q, **_kw: Answer(parts=(), covered=False, sources=near)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await ready(window)
            await sent(window, "Who feeds the cat?")
            view = window.chat_view
            assert "The documents do not answer this." in replies(user)[0]
            shown = texts(view.source_list)
            assert shown[:2] == ["Who feeds the cat?", "Closest sources"]
            assert "Read, not cited" not in shown
            assert not {"1", "2"} & set(shown)
            assert not view.cited_count.visible
            assert view.read_count.text == "Read 2"
            with user:
                view.select_source(view.turns[0].number, 0)
            assert view._open_selected is not None

        simulate(session, test, tmp_path)
