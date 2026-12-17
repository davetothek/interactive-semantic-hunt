"""Test how a chat of any front end is kept, listed, and gone on with."""

from pathlib import Path

import pytest

from ish.adapters.chat_store import ChatFolder
from ish.application.answer import Answer, AnswerPart
from ish.application.chat import Turn
from ish.application.files import Files
from ish.application.ports.chat_store import StoredChat, StoredTurn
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
