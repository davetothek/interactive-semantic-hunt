"""Test how a chat of any front end is kept, listed, and gone on with."""

import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from ish.adapters.chat_store import ChatFolder
from ish.application.answer import Answer, AnswerPart
from ish.application.chat import Chat, Turn
from ish.application.files import Files
from ish.application.ports.chat_store import StoredChat, StoredTurn
from ish.application.ports.language_model import TITLE_CHARS
from ish.domain.chunk import Chunk
from ish.interfaces import chat_log

BOOT = Chunk(
    path=Path("/tree/boot.c"),
    text="void arm(void) {}",
    kind="function",
    language="cpp",
    symbol="arm_watchdog",
    start_line=12,
    end_line=27,
)


def answer() -> Answer:
    return Answer(
        covered=True,
        parts=(AnswerPart("It arms the watchdog.", (BOOT,)),),
        sources=(BOOT,),
    )


def turn(question: str = "How does it boot?") -> Turn:
    return Turn(question, answer(), question, True)


class Session:
    def __init__(self, store, place: str = "/tree") -> None:
        self._store = store
        self.place = place
        self.files = Files()

    def credit_of(self, path: Path) -> str:
        return getattr(self, "credits", {}).get(path, "")

    def page_of(self, chunk: Chunk) -> str:
        return getattr(self, "pages", {}).get(chunk.path, "")

    def chat_store(self):
        return self._store


class TestRecorder:
    def test_each_turn_keeps_the_whole_chat(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        keep = chat_log.recorder(Session(store), clock=iter([10.0, 20.0]).__next__)
        keep("abc", (turn(),))
        keep("abc", (turn(), turn("And the watchdog?")))
        kept = store.load("abc")
        assert (kept.started, kept.updated, len(kept.turns)) == (10.0, 20.0, 2)
        first = kept.turns[0]
        assert first.said == "It arms the watchdog."
        assert "It arms the watchdog." in first.answer
        assert first.sources[0].path == "/tree/boot.c"
        assert (first.sources[0].start_line, first.sources[0].title) == (
            12,
            "arm_watchdog",
        )

    def test_a_chat_kept_before_keeps_when_it_started(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        store.save(StoredChat("abc", "/tree", 3.0, 4.0, ()))
        chat_log.recorder(Session(store), clock=lambda: 30.0)("abc", (turn(),))
        assert store.load("abc").started == 3.0

    def test_no_store_keeps_nothing(self) -> None:
        assert chat_log.recorder(Session(None)) is None

    def test_a_new_chat_keeps_its_own_turns_alone(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        store.save(StoredChat("other", "/tree", 1.0, 2.0, (StoredTurn("Q", "A", "A"),)))
        keep = chat_log.recorder(Session(store), clock=lambda: 30.0)
        keep("abc", (turn("one"),))
        keep("abc", (turn("one"), turn("two")))
        assert [t.question for t in store.load("abc").turns] == ["one", "two"]

    def test_a_server_is_a_place_with_no_folder(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 1.0)
        keep = chat_log.recorder(Session(store, "https://ish.example.com/mcp"))
        keep("abc", (turn(),))
        assert store.load("abc").place == "https://ish.example.com/mcp"

    def test_a_store_that_cannot_write_warns_and_the_chat_goes_on(self, caplog) -> None:
        class Broken:
            def load(self, _id):
                return None

            def save(self, _chat):
                raise OSError("disk full")

        chat_log.recorder(Session(Broken()))("abc", (turn(),))
        assert "Cannot keep the chat: disk full" in caplog.text


def stored(chat_id: str, place: str = "/tree", updated: float = 1.0) -> StoredChat:
    return StoredChat(
        chat_id,
        place,
        0.0,
        updated,
        (StoredTurn("Q1", "# Q1\n\nA1", "A1"), StoredTurn("Q2", "A2", "S2")),
    )


class TestKept:
    def test_the_history_of_a_kept_chat(self) -> None:
        assert chat_log.resumed(stored("a")) == "Q: Q1\nA: A1\n\nQ: Q2\nA: S2"

    def test_only_the_chats_of_the_place(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        store.save(stored("here", updated=2.0))
        store.save(stored("other", "/elsewhere", updated=3.0))
        assert [c.id for c in chat_log.kept(Session(store))] == ["here"]
        assert chat_log.kept(Session(None)) == []

    def test_a_listing_and_one_chat_in_full(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        store.save(stored("abc", updated=2.0))
        session = Session(store)
        assert chat_log.listing(session) == {
            "chats": [
                {
                    "chat": "abc",
                    "title": "Q1",
                    "questions": 2,
                    "started": 0.0,
                    "updated": 2.0,
                    "pinned": False,
                }
            ]
        }
        full = chat_log.listing(session, "abc")
        assert [t["question"] for t in full["turns"]] == ["Q1", "Q2"]
        assert full["turns"][0]["sources"] == []
        with pytest.raises(ValueError, match="No chat 'gone'"):
            chat_log.listing(session, "gone")

    def test_a_summary_names_the_count_and_the_first_question(self) -> None:
        line = chat_log.summary(stored("a"))
        assert line.endswith("2 questions  Q1")
        one = StoredChat("b", "/tree", 0.0, 0.0, (StoredTurn("Only", "", ""),))
        assert chat_log.summary(one).endswith("1 question  Only")
        assert StoredChat("c", "/tree", 0.0, 0.0).title == ""


class TestAnAnswerIsKeptAsAChat:
    """An answer of `ish ask` is a chat of one turn, so a chat goes on with it."""

    def test_the_answer_is_one_turn_under_an_id_of_an_ask(self, tmp_path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        session = Session(store)
        kept = chat_log.keep_answer(
            session, "How does it boot?", answer(), brief=False, clock=lambda: 7.0
        )
        assert kept is True
        [chat] = store.chats()
        assert (chat.place, chat.started, chat.updated) == ("/tree", 7.0, 7.0)
        [only] = chat.turns
        assert only.question == "How does it boot?"
        assert only.said == "It arms the watchdog."
        assert "It arms the watchdog." in only.answer
        assert only.sources[0].path == "/tree/boot.c"
        assert chat_log.last(session) == chat

    def test_no_store_keeps_nothing(self) -> None:
        assert chat_log.keep_answer(Session(None), "Q", answer(), brief=True) is False

    def test_a_store_that_cannot_write_keeps_nothing(self, caplog) -> None:
        class Broken:
            def load(self, _id):
                return None

            def save(self, _chat):
                raise OSError("disk full")

        kept = chat_log.keep_answer(Session(Broken()), "Q", answer(), brief=True)
        assert kept is False
        assert "Cannot keep the chat: disk full" in caplog.text


class TestContinuedChatKeepsItsTurns:
    """A chat that went on with a kept chat saved only its new turns.

    The kept turns were lost, so a second ``--continue`` or ``/resume``
    read no history of them.
    """

    def test_the_kept_turns_stay_in_front_of_the_new_ones(self, tmp_path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        store.save(
            StoredChat("abc", "/tree", 3.0, 4.0, (StoredTurn("Asked", "A", "S"),))
        )
        keep = chat_log.recorder(Session(store), clock=lambda: 30.0)
        keep("abc", (turn("one"),))
        keep("abc", (turn("one"), turn("two")))
        kept = store.load("abc")
        assert [t.question for t in kept.turns] == ["Asked", "one", "two"]
        assert (kept.started, kept.updated) == (3.0, 30.0)


class TestTheLastKeptChat:
    def test_the_chat_updated_last_of_the_place(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        store.save(stored("old", updated=2.0))
        store.save(stored("new", updated=5.0))
        store.save(stored("other", "/elsewhere", updated=8.0))
        found = chat_log.last(Session(store))
        assert found is not None and found.id == "new"

    def test_nothing_kept_is_none(self, tmp_path: Path) -> None:
        assert chat_log.last(Session(ChatFolder(tmp_path))) is None
        assert chat_log.last(Session(None)) is None


class TestAKeptChatWithNoTurnsIsLeftOut:
    """A chat file with no turn made --continue and /resume fail with IndexError."""

    def test_kept_and_last_leave_it_out(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        store.save(stored("full", updated=2.0))
        store.save(StoredChat("empty", "/tree", 0.0, 5.0, ()))
        session = Session(store)
        assert [c.id for c in chat_log.kept(session)] == ["full"]
        assert chat_log.last(session).id == "full"


class Titles:
    """A title writer that records each turn it reads, and gives its titles."""

    def __init__(self, *titles: str) -> None:
        self.titles = list(titles)
        self.read: list[str] = []

    def __call__(self, first: Turn) -> str:
        self.read.append(first.question)
        return self.titles.pop(0) if self.titles else ""


class TestTheTitleOfAChat:
    """The rerank model names a chat once, after its first answer."""

    @pytest.fixture(autouse=True)
    def at_once(self, monkeypatch) -> None:
        """Write each title on the thread of the turn, so a test reads it next."""
        monkeypatch.setattr(chat_log, "_spawn", lambda work: work())

    def test_the_first_answer_asks_once_and_the_store_keeps_it(
        self, tmp_path: Path
    ) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        titles = Titles("Watchdog at boot", "Another")
        keep = chat_log.recorder(Session(store), clock=lambda: 9.0, title=titles)
        keep("abc", (turn(),))
        keep("abc", (turn(), turn("And the timeout?")))
        assert titles.read == ["How does it boot?"]
        kept = store.load("abc")
        assert (kept.title, kept.name, len(kept.turns)) == (
            "Watchdog at boot",
            "Watchdog at boot",
            2,
        )

    def test_no_title_leaves_the_first_question_and_asks_no_more(
        self, tmp_path: Path
    ) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        titles = Titles()
        keep = chat_log.recorder(Session(store), title=titles)
        keep("abc", (turn(),))
        # A retry of the first question is one turn again, and asks no more.
        keep("abc", (turn("How does it start?"),))
        assert titles.read == ["How does it boot?"]
        assert store.load("abc").name == "How does it start?"

    def test_a_chat_that_goes_on_with_a_kept_one_keeps_its_title(
        self, tmp_path: Path
    ) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        store.save(
            StoredChat("abc", "/tree", 1.0, 2.0, (StoredTurn("Q", "A", "A"),), "Kept")
        )
        titles = Titles("New")
        chat_log.recorder(Session(store), title=titles)("abc", (turn(),))
        assert titles.read == []
        assert store.load("abc").title == "Kept"

    def test_a_kept_chat_with_no_title_gets_none_later(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        store.save(StoredChat("abc", "/tree", 1.0, 2.0, (StoredTurn("Q", "A", "A"),)))
        titles = Titles("New")
        chat_log.recorder(Session(store), title=titles)("abc", (turn(),))
        assert titles.read == []
        assert store.load("abc").name == "Q"

    def test_a_title_the_store_cannot_write_warns(self, caplog) -> None:
        class Once:
            saves = 0

            def load(self, _id):
                return None

            def save(self, _chat):
                self.saves += 1
                if self.saves > 1:
                    raise OSError("disk full")

        chat_log.recorder(Session(Once()), title=Titles("T"))("abc", (turn(),))
        assert "Cannot keep the chat: disk full" in caplog.text

    def test_a_title_that_fails_warns_and_the_chat_stays(
        self, tmp_path: Path, caplog
    ) -> None:
        def broken(_first: Turn) -> str:
            raise RuntimeError("no model")

        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        chat_log.recorder(Session(store), title=broken)("abc", (turn(),))
        assert "No title of the chat: no model" in caplog.text
        assert store.load("abc").name == "How does it boot?"


class TestTheTitleRunsOffTheTurn:
    """A title call held the reply, its footer, and the reply of MCP."""

    def test_the_turn_is_kept_at_once_and_the_title_lands_later(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        threads: list[threading.Thread] = []

        def spawn(work) -> None:
            thread = threading.Thread(target=work, daemon=True)
            threads.append(thread)
            thread.start()

        monkeypatch.setattr(chat_log, "_spawn", spawn)
        release = threading.Event()

        def slow(_first: Turn) -> str:
            # The model takes its time, and the turn must not wait for it.
            release.wait(10)
            return "Watchdog at boot"

        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        keep = chat_log.recorder(Session(store), clock=lambda: 9.0, title=slow)
        keep("abc", (turn(),))
        assert store.load("abc").title == ""
        keep("abc", (turn(), turn("And the timeout?")))
        release.set()
        threads[0].join(10)
        kept = store.load("abc")
        assert (kept.title, len(kept.turns)) == ("Watchdog at boot", 2)
        # A later save of a turn keeps the title.
        keep("abc", (turn(), turn("And the timeout?"), turn("And then?")))
        assert store.load("abc").title == "Watchdog at boot"

    def test_the_work_runs_on_a_daemon_thread(self) -> None:
        ran: list[bool] = []
        done = threading.Event()

        def work() -> None:
            ran.append(threading.current_thread().daemon)
            done.set()

        chat_log._spawn(work)
        assert done.wait(10)
        assert ran == [True]


def a_same(chat: Chat) -> Chat:
    """Return a chat with the id of *chat* and no turn of its own yet."""
    return Chat(lambda *_: answer(), conversation=chat.id)


def a_chat(*questions: str) -> Chat:
    def ask(asked: str, reading, brief: bool):
        return answer()

    chat = Chat(ask)
    for question in questions:
        chat.ask(question)
    return chat


class TestAChatThatAFrontEndLeaves:
    """A chat whose save failed was still called kept."""

    def _kept(self, store: ChatFolder, chat: Chat, turns: int) -> StoredChat:
        chat_log.recorder(Session(store))(chat.id, chat.turns[:turns])
        return store.load(chat.id)

    def test_a_store_with_each_turn_gives_the_chat(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path)
        chat = a_chat("one", "two")
        kept = self._kept(store, chat, 2)
        assert chat_log.for_return(Session(store), chat) == kept
        assert not chat_log.is_unkept(Session(store), chat)

    def test_a_chat_that_went_on_is_kept_with_the_turns_before_it(
        self, tmp_path: Path
    ) -> None:
        store = ChatFolder(tmp_path)
        chat = a_chat("three")
        store.save(StoredChat(chat.id, "/tree", 1.0, time.time(), stored("x").turns))
        assert len(chat_log.for_return(Session(store), a_same(chat)).turns) == 2
        assert chat_log.is_unkept(Session(store), chat)
        kept = self._kept(store, chat, 1)
        assert len(kept.turns) == 3
        assert chat_log.for_return(Session(store), chat) == kept

    @pytest.mark.parametrize("held", [0, 1])
    def test_a_turn_that_the_store_lacks_makes_it_unkept(
        self, tmp_path: Path, held: int
    ) -> None:
        store = ChatFolder(tmp_path)
        chat = a_chat("one", "two")
        if held:
            self._kept(store, chat, held)
        assert chat_log.for_return(Session(store), chat) is None
        assert chat_log.is_unkept(Session(store), chat)

    @pytest.mark.parametrize("failure", [OSError("denied"), RuntimeError("no home")])
    def test_a_store_that_cannot_be_read_holds_nothing(
        self, monkeypatch, caplog, failure
    ) -> None:
        def broken() -> None:
            raise failure

        session = Session(None)
        monkeypatch.setattr(session, "chat_store", broken)
        assert chat_log.is_unkept(session, a_chat("one"))
        assert f"Cannot read the kept chat: {failure}" in caplog.text

    def test_a_chat_with_no_turn_has_nothing_to_lose(self, tmp_path: Path) -> None:
        for store in (None, ChatFolder(tmp_path)):
            assert chat_log.for_return(Session(store), a_chat()) is None
            assert not chat_log.is_unkept(Session(store), a_chat())


class TestCurrent:
    def test_the_store_gives_every_turn(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        chat = a_chat("one")
        whole = StoredChat(chat.id, "/tree", 1.0, 2.0, stored("x").turns)
        store.save(whole)
        assert chat_log.current(Session(store), chat) == whole

    def test_with_no_store_the_chat_gives_its_own_turns(self) -> None:
        kept = chat_log.current(Session(None), a_chat("one", "two"))
        assert [t.question for t in kept.turns] == ["one", "two"]
        assert kept.place == "/tree"
        assert kept.turns[0].sources[0].path == "/tree/boot.c"

    def test_a_chat_with_no_turn_has_nothing(self) -> None:
        with pytest.raises(LookupError, match="no turn yet"):
            chat_log.current(Session(None), a_chat())


class TestFork:
    """/fork keeps the first turns of a chat as a new chat, under a new id."""

    def test_a_fork_keeps_the_turns_up_to_n(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        chat = a_chat("one", "two", "three")
        held = chat_log.current(Session(store), chat)
        store.save(replace(held, started=3.0, updated=4.0))
        forked = chat_log.fork(Session(store), chat, 2, clock=lambda: 7.0)
        assert [t.question for t in forked.turns] == ["one", "two"]
        assert forked.id != chat.id
        # The fork began when its turns were answered, and lists first.
        assert (forked.started, forked.updated) == (3.0, 7.0)
        assert store.chats()[0].id == forked.id
        assert forked.title == "one (fork)"
        assert store.load(forked.id) == forked

    def test_a_fork_of_a_fork_says_fork_once_and_fits_a_title(self) -> None:
        twice = StoredChat("a", "/tree", 0.0, 0.0, (), "Boot (fork)")
        assert chat_log.forked_title(twice) == "Boot (fork)"
        long = StoredChat("a", "/tree", 0.0, 0.0, (), "word " * 40)
        title = chat_log.forked_title(long)
        assert len(title) == TITLE_CHARS
        assert title.endswith("… (fork)")

    def test_no_number_keeps_every_turn(self) -> None:
        forked = chat_log.fork(Session(None), a_chat("one", "two"))
        assert len(forked.turns) == 2

    @pytest.mark.parametrize("upto", [0, 3])
    def test_a_turn_the_chat_lacks_is_refused(self, upto: int) -> None:
        with pytest.raises(ValueError, match="/fork 1 to /fork 2"):
            chat_log.fork(Session(None), a_chat("one", "two"), upto)


class TestTitleOf:
    def test_the_title_the_store_keeps(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        chat = a_chat("one")
        store.save(StoredChat(chat.id, "/tree", 1.0, 2.0, stored("x").turns, "Boot"))
        assert chat_log.title_of(Session(store), chat) == "Boot"

    def test_else_the_first_question_or_nothing(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        assert chat_log.title_of(Session(store), a_chat("one", "two")) == "one"
        assert chat_log.title_of(Session(None), a_chat()) == ""


class TestExported:
    """/export writes what a kept chat holds, as Markdown or as JSON."""

    def test_json_is_the_chat_in_full_with_its_place(self) -> None:
        data = json.loads(chat_log.exported(stored("abc"), "json"))
        assert (data["chat"], data["title"], data["place"]) == ("abc", "Q1", "/tree")
        assert [t["question"] for t in data["turns"]] == ["Q1", "Q2"]

    def test_markdown_gives_each_turn_a_heading_and_its_own_footnotes(self) -> None:
        answer_text = (
            "# Q1\n\nIt arms [^1].\n\n## Sources\n\n[^1]: boot.c:12-27\n\n"
            "```sh\n# a comment [^1]\n```"
        )
        chat = StoredChat(
            "abc",
            "/tree",
            0.0,
            0.0,
            (StoredTurn("Q1", answer_text, "S"), StoredTurn("Q2", "A2 [^1]", "S")),
            "Boot",
        )
        text = chat_log.exported(chat)
        assert text.startswith("# Boot\n\n- Place: /tree\n")
        assert "## 1. Q1\n\nIt arms [^1-1].\n\n### Sources\n\n[^1-1]: boot.c" in text
        assert "```sh\n# a comment [^1]\n```" in text
        assert "## 2. Q2\n\nA2 [^2-1]\n" in text
        assert "# Q1\n" not in text.replace("## 1. Q1", "")

    def test_another_form_is_refused(self) -> None:
        with pytest.raises(ValueError, match="no form of an export"):
            chat_log.exported(stored("abc"), "pdf")


class TestATitleKeepsTheTurnsOfAnotherWriter:
    """The title wrote its own copy of a chat over the turns a resume kept."""

    def test_a_resume_that_asks_again_before_the_title_keeps_its_turn(
        self, tmp_path: Path
    ) -> None:
        from ish.interfaces.conversation import Conversation
        from tests.unit.interfaces.test_conversation import Session as Asking

        go = threading.Event()
        landed: list[tuple[str, str]] = []

        class Slow(Asking):
            def chat_store(self):
                return store

            def title(self, turn: object) -> str:
                go.wait(10)
                return "Watchdog reset"

        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        conversation = Conversation(Slow(), on_title=lambda *got: landed.append(got))
        conversation.reply("first q")
        chat_id = conversation.chat.id
        # The person opens the same chat again from the list, and asks on.
        conversation.resume(store.load(chat_id))
        conversation.reply("second q")
        go.set()
        for thread in list(chat_log._running):
            thread.join(10)
        kept = store.load(chat_id)
        assert [t.question for t in kept.turns] == ["first q", "second q"]
        assert kept.title == "Watchdog reset"
        assert landed == [(chat_id, "Watchdog reset")]
        # The chat that went on keeps the title at its next save.
        conversation.reply("third q")
        kept = store.load(chat_id)
        assert (kept.title, len(kept.turns)) == ("Watchdog reset", 3)

    def test_a_title_the_store_cannot_write_tells_no_one(self, monkeypatch) -> None:
        monkeypatch.setattr(chat_log, "_spawn", lambda work: work())
        landed: list[tuple[str, str]] = []

        class Once:
            saves = 0

            def load(self, _id):
                return None

            def save(self, _chat):
                self.saves += 1
                if self.saves > 1:
                    raise OSError("disk full")

        keep = chat_log.recorder(
            Session(Once()),
            title=lambda first: "T",
            on_title=lambda *got: landed.append(got),
        )
        keep("abc", (turn(),))
        assert landed == []


class TestTheEndOfTheProcessWaitsForATitle:
    """A title cut off at exit left its claude child and an ish-ask folder."""

    def test_the_wait_ends_with_the_title(self) -> None:
        go = threading.Event()
        chat_log._spawn(lambda: go.wait(10))
        go.set()
        chat_log.wait_for_titles(10)
        assert not chat_log._running

    def test_the_wait_has_a_bound(self) -> None:
        go = threading.Event()
        chat_log._spawn(lambda: go.wait(10))
        chat_log.wait_for_titles(0.01)
        assert chat_log._running
        go.set()
        chat_log.wait_for_titles(10)
        assert not chat_log._running


class StuckTitle:
    """A title thread that runs, and whose wait the person ends with Ctrl-C."""

    def is_alive(self) -> bool:
        return True

    def join(self, timeout: float | None = None) -> None:
        raise KeyboardInterrupt


class TestTheWaitForATitleSaysSo:
    """The end of the process waited for a title and said nothing."""

    def test_no_title_on_its_way_says_nothing(self, capsys) -> None:
        chat_log.wait_for_titles(10)
        capsys.readouterr()
        chat_log.wait_for_titles(10)
        assert capsys.readouterr().err == ""

    def test_a_title_on_its_way_names_the_wait(self, capsys) -> None:
        go = threading.Event()
        chat_log._spawn(lambda: go.wait(10))
        chat_log.wait_for_titles(0.01)
        go.set()
        chat_log.wait_for_titles(10)
        assert f"{chat_log.WAITING}\n" in capsys.readouterr().err

    def test_ctrl_c_ends_the_wait_with_no_traceback(self, capsys) -> None:
        stuck = StuckTitle()
        with chat_log._running_lock:
            chat_log._running.add(stuck)  # type: ignore[arg-type]
        try:
            chat_log.wait_for_titles(10)
        finally:
            with chat_log._running_lock:
                chat_log._running.discard(stuck)  # type: ignore[arg-type]
        assert capsys.readouterr().err == f"{chat_log.WAITING}\n\n"


class TestATitleForAWindowThatClosed:
    """A title that came after the window closed raised on its thread."""

    def test_the_failure_of_the_listener_stays_on_the_thread(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        import logging

        monkeypatch.setattr(chat_log, "_spawn", lambda work: work())

        def closed(chat_id: str, title: str) -> None:
            raise RuntimeError("Event loop is closed")

        store = ChatFolder(tmp_path, clock=lambda: 50.0)
        caplog.set_level(logging.DEBUG, logger=chat_log.log.name)
        chat_log.recorder(Session(store), title=lambda first: "T", on_title=closed)(
            "abc", (turn(),)
        )
        assert store.load("abc").title == "T"
        assert "No window showed the title of the chat" in caplog.text


class TestPinAndDeleteAKeptChat:
    """chat_log alone pins, unpins, and deletes a kept chat, for every front end."""

    def test_a_pinned_chat_lists_first_and_keeps_its_time(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        for chat_id, updated in (("a", 1.0), ("b", 2.0), ("c", 3.0)):
            store.save(stored(chat_id, updated=updated))
        session = Session(store)
        pinned = chat_log.pin_chat(session, "a")
        assert (pinned.pinned, pinned.updated) == (True, 1.0)
        assert [c.id for c in chat_log.kept(session)] == ["a", "c", "b"]
        listed = chat_log.listing(session)["chats"]
        assert [(c["chat"], c["pinned"]) for c in listed] == [
            ("a", True),
            ("c", False),
            ("b", False),
        ]
        assert chat_log.listing(session, "a")["pinned"] is True
        assert "pinned  Q1" in chat_log.summary(store.load("a"))
        assert chat_log.unpin_chat(session, "a", clock=lambda: 4.0).pinned is False
        # An unpinned chat is updated at the unpin, so it lists first.
        assert [c.id for c in chat_log.kept(session)] == ["a", "c", "b"]
        assert "pinned" not in chat_log.summary(store.load("a"))

    def test_a_delete_removes_the_file_and_returns_the_chat(
        self, tmp_path: Path
    ) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        store.save(stored("a"))
        session = Session(store)
        assert chat_log.delete_chat(session, "a").id == "a"
        assert not (tmp_path / "a.json").exists()
        assert chat_log.kept(session) == []

    @pytest.mark.parametrize(
        "change", [chat_log.pin_chat, chat_log.unpin_chat, chat_log.delete_chat]
    )
    def test_only_a_kept_chat_of_the_place_changes(
        self, tmp_path: Path, change
    ) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        store.save(stored("there", place="/other"))
        store.save(StoredChat("empty", "/tree", 0.0, 1.0))
        session = Session(store)
        for chat_id in ("gone", "there", "empty"):
            with pytest.raises(ValueError, match=f"No chat '{chat_id}'"):
                change(session, chat_id)
        assert (tmp_path / "there.json").exists()
        with pytest.raises(ValueError, match="keep_chats is off"):
            change(Session(None), "there")

    def test_a_turn_keeps_a_pin_that_a_person_set_while_the_chat_ran(
        self, tmp_path: Path
    ) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        session = Session(store)
        keep = chat_log.recorder(session, clock=lambda: 5.0)
        keep("abc", (turn(),))
        chat_log.pin_chat(session, "abc")
        keep("abc", (turn(), turn("And then?")))
        assert store.load("abc").pinned is True
        chat_log.unpin_chat(session, "abc")
        keep("abc", (turn(), turn("And then?"), turn("Why?")))
        assert store.load("abc").pinned is False

    def test_a_kept_chat_that_goes_on_keeps_its_pin(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        store.save(replace(stored("abc"), pinned=True))
        chat_log.recorder(Session(store), clock=lambda: 5.0)("abc", (turn(),))
        kept = store.load("abc")
        assert (kept.pinned, len(kept.turns)) == (True, 3)

    def test_a_turn_after_a_delete_by_another_writer_keeps_the_chat_again(
        self, tmp_path: Path
    ) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        session = Session(store)
        keep = chat_log.recorder(session, clock=lambda: 5.0)
        keep("abc", (turn(),))
        store.delete("abc")
        keep("abc", (turn(), turn("And then?")))
        kept = store.load("abc")
        assert (kept.pinned, len(kept.turns)) == (False, 2)


class TestATitleLandsNowhereAfterADelete:
    """A title on its way wrote the file of a deleted chat again."""

    def test_the_title_of_a_deleted_chat_writes_no_file(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        session = Session(store)
        works: list = []
        landed: list[str] = []
        monkeypatch.setattr(chat_log, "_spawn", works.append)
        keep = chat_log.recorder(
            session,
            clock=lambda: 5.0,
            title=Titles("Late"),
            on_title=lambda _id, title: landed.append(title),
        )
        keep("gone1", (turn(),))
        chat_log.delete_chat(session, "gone1")
        [work] = works
        work()
        assert store.load("gone1") is None
        assert landed == []


class TestATurnLandsNowhereAfterADelete:
    """A reply that ends after the delete of its chat kept the chat again."""

    def test_the_turn_of_a_deleted_chat_writes_no_file(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        session = Session(store)
        saved: set[str] = set()
        keep = chat_log.recorder(session, clock=lambda: 5.0, saved=saved)
        keep("gone2", (turn(),))
        chat_log.delete_chat(session, "gone2")
        saved.clear()
        keep("gone2", (turn(), turn()))
        assert store.load("gone2") is None
        assert saved == set()


class TestContinueGoesOnWithTheChatUpdatedLast:
    """--continue and the c key opened a pinned chat, not the last one asked."""

    def test_a_pinned_older_chat_is_not_the_last(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        store.save(replace(stored("old", updated=1.0), pinned=True))
        store.save(stored("new", updated=2.0))
        session = Session(store)
        assert chat_log.kept(session)[0].id == "old"
        assert chat_log.last(session).id == "new"
        assert chat_log.last(Session(None)) is None


class TestAnUnpinKeepsAnOldChat:
    """An unpin saved the chat, and the save dropped a pinned chat past its age."""

    def test_an_unpinned_chat_is_updated_now_and_stays(self, tmp_path: Path) -> None:
        from ish.adapters.chat_store.file import DAY

        now = 100 * DAY
        store = ChatFolder(tmp_path, clock=lambda: now, max_days=90)
        store.save(replace(stored("old", updated=1.0), pinned=True))
        store.save(stored("other", updated=now - DAY))
        session = Session(store)
        unpinned = chat_log.unpin_chat(session, "old", clock=lambda: now)
        assert (unpinned.pinned, unpinned.updated) == (False, now)
        assert store.load("old") is not None
        assert [c.id for c in chat_log.kept(session)] == ["old", "other"]

    def test_switch_pin_pins_and_unpins(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        store.save(stored("a"))
        session = Session(store)
        pinned = chat_log.switch_pin(session, store.load("a"))
        assert pinned.pinned
        assert not chat_log.switch_pin(session, pinned).pinned


class TestAFileOfAnotherId:
    """A file copied by hand holds a chat whose id is not its file name."""

    def test_a_pin_and_a_delete_say_so(self, tmp_path: Path) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        store.save(stored("a"))
        (tmp_path / "copy.json").write_text((tmp_path / "a.json").read_text())
        session = Session(store)
        for change in (chat_log.pin_chat, chat_log.delete_chat):
            with pytest.raises(ValueError, match="holds the chat 'a'"):
                change(session, "copy")
        assert (tmp_path / "copy.json").exists()


class TestATitleDuringADelete:
    """A delete from another thread while the title read or wrote the chat.

    The delete landed between the check of the title and its write, and
    the title brought the file back.
    """

    # How long the thread of the title gives the delete to run. With the
    # lock, the delete waits for the title, and the join runs out.
    WAIT = 0.2

    @pytest.mark.parametrize("step", ["load", "save"])
    def test_the_file_stays_deleted(self, tmp_path: Path, monkeypatch, step) -> None:
        store = ChatFolder(tmp_path, clock=lambda: 9.0)
        session = Session(store)
        works: list = []
        monkeypatch.setattr(chat_log, "_spawn", works.append)
        keep = chat_log.recorder(session, clock=lambda: 5.0, title=Titles("Late"))
        chat_id = f"race-{step}"
        keep(chat_id, (turn(),))
        real = getattr(store, step)
        deleters: list[threading.Thread] = []

        def hooked(*args):
            # The person deletes the chat as the thread of the title reads
            # or writes it, from a thread of their own.
            if threading.current_thread().name == "title" and not deleters:
                deleter = threading.Thread(
                    target=chat_log.delete_chat, args=(session, chat_id)
                )
                deleters.append(deleter)
                deleter.start()
                deleter.join(self.WAIT)
            return real(*args)

        monkeypatch.setattr(store, step, hooked)
        [work] = works
        title = threading.Thread(target=work, name="title")
        title.start()
        title.join()
        [deleter] = deleters
        deleter.join()
        assert ChatFolder(tmp_path).load(chat_id) is None


@pytest.mark.parametrize("form", ["md", "json"])
def test_an_export_takes_the_credit_of_a_source_along(tmp_path: Path, form) -> None:
    store = ChatFolder(tmp_path)
    session = Session(store)
    session.credits = {Path("/tree/boot.c"): "Example Wiki"}
    keep = chat_log.recorder(session)
    keep("abc", (turn(),))
    kept = store.load("abc")
    assert chat_log.exported(kept, form).count("Credit: Example Wiki") == 1
