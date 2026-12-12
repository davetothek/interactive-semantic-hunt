"""Test the folder that keeps the chats of a user."""

import json
import stat
from pathlib import Path

import pytest

from ish.adapters.chat_store import ChatFolder
from ish.adapters.chat_store.file import DAY
from ish.application.ports.chat_store import (
    ChatStore,
    StoredChat,
    StoredSource,
    StoredTurn,
)

TURN = StoredTurn(
    "How does it boot?",
    "# How does it boot?\n\nIt arms the watchdog [^1].",
    "It arms the watchdog.",
    (StoredSource("/tree/boot.c", 12, 27, "arm_watchdog"),),
)


def chat(chat_id: str, updated: float, place: str = "/tree") -> StoredChat:
    return StoredChat(chat_id, place, updated - 1, updated, (TURN,))


class TestChatFolder:
    def test_it_is_a_chat_store(self, tmp_path: Path) -> None:
        assert isinstance(ChatFolder(tmp_path), ChatStore)

    def test_a_chat_is_kept_and_read_again(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path / "chats", clock=lambda: 100.0)
        folder.save(chat("abc", 100.0))
        assert folder.load("abc") == chat("abc", 100.0)
        assert folder.load("abc").title == "How does it boot?"

    def test_only_the_user_reads_a_chat(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path / "chats", clock=lambda: 1.0)
        folder.save(chat("abc", 1.0))
        mode = (tmp_path / "chats" / "abc.json").stat().st_mode
        assert stat.S_IMODE(mode) == 0o600
        assert stat.S_IMODE((tmp_path / "chats").stat().st_mode) == 0o700

    def test_a_save_replaces_the_chat_of_the_same_id(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path, clock=lambda: 5.0)
        folder.save(chat("abc", 1.0))
        longer = StoredChat("abc", "/tree", 0.0, 5.0, (TURN, TURN))
        folder.save(longer)
        assert folder.chats() == [longer]

    def test_the_chat_updated_last_comes_first(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path, clock=lambda: 10.0)
        for chat_id, updated in (("a", 1.0), ("c", 3.0), ("b", 2.0)):
            folder.save(chat(chat_id, updated))
        assert [c.id for c in folder.chats()] == ["c", "b", "a"]

    def test_past_the_count_the_oldest_goes(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path, clock=lambda: 10.0, max_chats=2)
        for number in range(3):
            folder.save(chat(f"c{number}", float(number + 1)))
        assert [c.id for c in folder.chats()] == ["c2", "c1"]

    def test_past_the_days_a_chat_goes(self, tmp_path: Path) -> None:
        now = 100 * DAY
        folder = ChatFolder(tmp_path, clock=lambda: now, max_days=90)
        folder.save(chat("old", now - 91 * DAY))
        folder.save(chat("new", now - 89 * DAY))
        assert [c.id for c in folder.chats()] == ["new"]

    def test_no_folder_holds_no_chat(self, tmp_path: Path) -> None:
        assert ChatFolder(tmp_path / "none").chats() == []
        assert ChatFolder(tmp_path / "none").load("abc") is None

    def test_a_delete_forgets_the_chat(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path, clock=lambda: 1.0)
        folder.save(chat("abc", 1.0))
        folder.delete("abc")
        folder.delete("abc")
        assert folder.chats() == []

    @pytest.mark.parametrize("bad", ["../escape", "a/b", "", "x" * 65])
    def test_an_id_that_could_name_another_file_is_no_id(
        self, tmp_path: Path, bad: str
    ) -> None:
        folder = ChatFolder(tmp_path)
        assert folder.load(bad) is None
        folder.delete(bad)
        with pytest.raises(ValueError, match="no id of a chat"):
            folder.save(chat(bad, 1.0))

    def test_a_file_that_does_not_read_is_left_out_and_kept(
        self, tmp_path: Path, caplog
    ) -> None:
        folder = ChatFolder(tmp_path, clock=lambda: 1.0)
        folder.save(chat("good", 1.0))
        (tmp_path / "bad.json").write_text("not json")
        (tmp_path / "half.json").write_text(json.dumps({"id": "half"}))
        assert [c.id for c in folder.chats()] == ["good"]
        assert (tmp_path / "bad.json").exists()
        assert "Cannot read the chat" in caplog.text
