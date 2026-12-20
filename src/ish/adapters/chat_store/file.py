"""Keep the chats of a user as one JSON file each, in a folder only the user reads.

A chat that no one updated for ``MAX_DAYS`` days goes, and so does each
chat past the ``MAX_CHATS`` updated last. A pinned chat never goes, and
does not count against ``MAX_CHATS``. A file that cannot be read is left
out of the list, and stays on the disk for the person to read.

A file holds the ``title`` of its chat, and ``pinned``. A file with no
``title`` reads as a chat with no title, and a file with no ``pinned``
as a chat that is not pinned. A release that does not know a key
ignores it, so each release reads the files of the other.
"""

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from ish.application.ports.chat_store import StoredChat, StoredSource, StoredTurn

log = logging.getLogger(__name__)

MAX_CHATS = 200
MAX_DAYS = 90
DAY = 24 * 60 * 60

FILE_MODE = 0o600
DIRECTORY_MODE = 0o700

# The id of a chat names its file, so it holds no path separator.
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class ChatFolder:
    """Keep each chat in ``<folder>/<id>.json``."""

    def __init__(
        self,
        folder: Path,
        *,
        clock: Callable[[], float] = time.time,
        max_chats: int = MAX_CHATS,
        max_days: int = MAX_DAYS,
    ) -> None:
        """Keep the chats in *folder*. Create it at the first save."""
        self._folder = folder
        self._clock = clock
        self._max_chats = max_chats
        self._max_age = max_days * DAY

    def save(self, chat: StoredChat) -> None:
        """Write *chat* in place of its file, then drop the chats past the limits."""
        path = self._path(chat.id)
        self._folder.mkdir(parents=True, exist_ok=True, mode=DIRECTORY_MODE)
        # A name of its own for each writer: the thread of a title and a
        # turn of the same chat, or two processes, never share one.
        written = path.with_name(
            f".{chat.id}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            written.write_text(json.dumps(asdict(chat), ensure_ascii=False), "utf-8")
            os.chmod(written, FILE_MODE)
            os.replace(written, path)
        except BaseException:
            # A file half written holds a chat: it goes, and the error stays.
            written.unlink(missing_ok=True)
            raise
        self._prune()

    def chats(self) -> list[StoredChat]:
        """Return every chat that reads, the one updated last first."""
        if not self._folder.is_dir():
            return []
        found = [self._read(p) for p in self._folder.glob("*.json")]
        kept = [c for c in found if c is not None]
        return sorted(kept, key=lambda c: c.updated, reverse=True)

    def load(self, chat_id: str) -> StoredChat | None:
        """Return the chat with *chat_id*, or None."""
        if not _ID.fullmatch(chat_id):
            return None
        return self._read(self._path(chat_id))

    def delete(self, chat_id: str) -> None:
        """Remove the file of the chat with *chat_id*."""
        if _ID.fullmatch(chat_id):
            self._path(chat_id).unlink(missing_ok=True)

    def _path(self, chat_id: str) -> Path:
        if not _ID.fullmatch(chat_id):
            raise ValueError(f"{chat_id!r} is no id of a chat.")
        return self._folder / f"{chat_id}.json"

    def _prune(self) -> None:
        """Drop the chats past the limits, and each temporary file a day old.

        Count no pinned chat, and drop none.

        A process that stopped while it wrote leaves its temporary file,
        which no later save of its name replaces.
        """
        now = self._clock()
        oldest = now - self._max_age
        unpinned = [chat for chat in self.chats() if not chat.pinned]
        for index, chat in enumerate(unpinned):
            if index >= self._max_chats or chat.updated < oldest:
                self.delete(chat.id)
        for left in self._folder.glob(".*.tmp"):
            try:
                if left.stat().st_mtime < now - DAY:
                    left.unlink()
            except FileNotFoundError:
                continue

    @staticmethod
    def _read(path: Path) -> StoredChat | None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            turns = tuple(
                StoredTurn(
                    t["question"],
                    t["answer"],
                    t.get("said", ""),
                    tuple(StoredSource(**s) for s in t.get("sources", ())),
                )
                for t in raw["turns"]
            )
            # A chat kept before titles or pins has no title and no pin,
            # and reads as before.
            return StoredChat(
                raw["id"],
                raw["place"],
                raw["started"],
                raw["updated"],
                turns,
                str(raw.get("title") or ""),
                raw.get("pinned") is True,
            )
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("Cannot read the chat %s: %s", path, exc)
            return None
