"""Chat store protocol definition.

Satisfied by adapters that keep the chats of a user between runs, so a
person can read a chat again and continue it. A chat holds the question
and the answer of each turn, and the sources each answer cited, by path
and lines. It holds no text of a source.
"""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class StoredSource:
    """One source an answer cited: where it is, and its title."""

    path: str
    start_line: int
    end_line: int
    title: str = ""


@dataclass(frozen=True, slots=True)
class StoredTurn:
    """One question of a chat, its answer as Markdown, and the sources cited.

    *said* is the part of the answer that a source stands behind, which
    the history of a continued chat gives the model again.
    """

    question: str
    answer: str
    said: str
    sources: tuple[StoredSource, ...] = ()


@dataclass(frozen=True, slots=True)
class StoredChat:
    """One chat: its id, the place it read, when it ran, its turns, and its title.

    *place* is the path of a tree, or the URL of a server. *title* is the
    short title that the rerank model wrote, or empty. A chat kept before
    titles has none. *pinned* is True for a chat that a person pinned: it
    lists first, and the store never drops it for its age or its count.
    """

    id: str
    place: str
    started: float
    updated: float
    turns: tuple[StoredTurn, ...] = ()
    title: str = ""
    pinned: bool = False

    @property
    def name(self) -> str:
        """Return what names the chat: its title, or else its first question."""
        if self.title:
            return self.title
        return self.turns[0].question if self.turns else ""


@runtime_checkable
class ChatStore(Protocol):
    """Contract for keeping the chats of a user."""

    def save(self, chat: StoredChat) -> None:
        """Keep *chat* in place of the chat with its id, and drop the oldest.

        Drop no pinned chat.
        """
        ...

    def chats(self) -> list[StoredChat]:
        """Return every chat kept, the one updated last first."""
        ...

    def load(self, chat_id: str) -> StoredChat | None:
        """Return the chat with *chat_id*, or None."""
        ...

    def delete(self, chat_id: str) -> None:
        """Forget the chat with *chat_id*."""
        ...
