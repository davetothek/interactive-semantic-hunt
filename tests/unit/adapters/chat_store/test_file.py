"""Test the folder that keeps the chats of a user."""

import json
import os
import stat
from dataclasses import replace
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
        assert folder.load("abc").name == "How does it boot?"

    def test_only_the_user_reads_a_chat(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path / "chats", clock=lambda: 1.0)
        folder.save(chat("abc", 1.0))
        mode = (tmp_path / "chats" / "abc.json").stat().st_mode
        assert stat.S_IMODE(mode) == 0o600
        assert stat.S_IMODE((tmp_path / "chats").stat().st_mode) == 0o700

    def test_each_writer_writes_a_file_of_its_own_first(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Two writers of one chat shared <id>.tmp, and one could move the other's."""
        import threading

        moved: list[str] = []
        real = os.replace

        def replace(source, target) -> None:
            moved.append(Path(source).name)
            real(source, target)

        monkeypatch.setattr(os, "replace", replace)
        folder = ChatFolder(tmp_path, clock=lambda: 1.0)
        folder.save(chat("abc", 1.0))
        assert moved == [f".abc.{os.getpid()}.{threading.get_ident()}.tmp"]
        assert [p.name for p in tmp_path.iterdir()] == ["abc.json"]

    def test_a_write_that_fails_leaves_no_file_of_its_own(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A save that failed left its temporary file in the folder for ever."""

        def full(source, target) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(os, "replace", full)
        folder = ChatFolder(tmp_path, clock=lambda: 1.0)
        with pytest.raises(OSError, match="disk full"):
            folder.save(chat("abc", 1.0))
        assert list(tmp_path.iterdir()) == []

    def test_a_save_drops_a_temporary_file_a_day_old(self, tmp_path: Path) -> None:
        now = 10 * DAY
        old = tmp_path / ".gone.1.2.tmp"
        fresh = tmp_path / ".writing.1.3.tmp"
        for path, when in ((old, now - DAY - 1), (fresh, now - 60)):
            path.write_text("{")
            os.utime(path, (when, when))
        # A link to no file is gone by the time its age is read.
        (tmp_path / ".vanished.1.4.tmp").symlink_to(tmp_path / "nowhere")
        ChatFolder(tmp_path, clock=lambda: now).save(chat("abc", now))
        assert sorted(p.name for p in tmp_path.iterdir()) == [
            ".vanished.1.4.tmp",
            ".writing.1.3.tmp",
            "abc.json",
        ]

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

    @pytest.mark.parametrize("bad", ["../escape", "a/b", "", "x" * 65, "abc\n"])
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


class TestTheTitleOfAChat:
    """A file keeps the title of its chat, and a file with none reads as before."""

    def test_a_title_is_kept_and_names_the_chat(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path, clock=lambda: 2.0)
        titled = StoredChat("abc", "/tree", 1.0, 2.0, (TURN,), "Watchdog at boot")
        folder.save(titled)
        assert folder.load("abc") == titled
        assert folder.load("abc").name == "Watchdog at boot"
        raw = json.loads((tmp_path / "abc.json").read_text())
        assert raw["title"] == "Watchdog at boot"

    def test_a_file_kept_before_titles_reads_with_none(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path, clock=lambda: 2.0)
        folder.save(chat("abc", 2.0))
        path = tmp_path / "abc.json"
        raw = json.loads(path.read_text())
        del raw["title"]
        path.write_text(json.dumps(raw))
        kept = folder.load("abc")
        assert kept.title == ""
        assert kept.name == "How does it boot?"

    def test_a_key_the_reader_does_not_know_is_ignored(self, tmp_path: Path) -> None:
        # A release that knows no title reads a file of a newer one the same
        # way: it takes the keys it knows.
        folder = ChatFolder(tmp_path, clock=lambda: 2.0)
        folder.save(chat("abc", 2.0))
        path = tmp_path / "abc.json"
        raw = json.loads(path.read_text()) | {"later": 1}
        path.write_text(json.dumps(raw))
        assert folder.load("abc") == chat("abc", 2.0)


class TestAPinnedChat:
    """A file keeps the pin of its chat. A pinned chat never goes."""

    def test_a_pin_is_kept_and_read_again(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path, clock=lambda: 2.0)
        pinned = StoredChat("abc", "/tree", 1.0, 2.0, (TURN,), pinned=True)
        folder.save(pinned)
        assert folder.load("abc") == pinned
        assert json.loads((tmp_path / "abc.json").read_text())["pinned"] is True

    def test_a_file_kept_before_pins_reads_as_not_pinned(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path, clock=lambda: 2.0)
        folder.save(chat("abc", 2.0))
        path = tmp_path / "abc.json"
        raw = json.loads(path.read_text())
        del raw["pinned"]
        path.write_text(json.dumps(raw))
        assert folder.load("abc").pinned is False

    def test_a_pin_that_is_no_true_reads_as_not_pinned(self, tmp_path: Path) -> None:
        folder = ChatFolder(tmp_path, clock=lambda: 2.0)
        folder.save(chat("abc", 2.0))
        path = tmp_path / "abc.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | {"pinned": "yes"}))
        assert folder.load("abc").pinned is False

    def test_past_the_count_a_pinned_chat_stays_and_counts_for_none(
        self, tmp_path: Path
    ) -> None:
        folder = ChatFolder(tmp_path, clock=lambda: 10.0, max_chats=2)
        folder.save(replace(chat("kept", 1.0), pinned=True))
        for number in range(3):
            folder.save(chat(f"c{number}", float(number + 2)))
        assert [c.id for c in folder.chats()] == ["c2", "c1", "kept"]

    def test_past_the_days_a_pinned_chat_stays(self, tmp_path: Path) -> None:
        now = 100 * DAY
        folder = ChatFolder(tmp_path, clock=lambda: now, max_days=90)
        folder.save(replace(chat("old", now - 91 * DAY), pinned=True))
        folder.save(chat("new", now - 89 * DAY))
        assert [c.id for c in folder.chats()] == ["new", "old"]
