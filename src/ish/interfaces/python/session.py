"""The contract that the session of a tree here and of a server both keep.

``Ish`` reads a tree on this machine and ``RemoteIsh`` reads the tree of a
server. A front end that works with either one takes a ``Session``, and
calls each method the same way. ``tests/unit/interfaces/python/test_session.py``
fails when the two drift.

``search`` and ``listing`` stay out. ``Ish`` returns matches and entries,
and ``RemoteIsh`` returns the lines and the JSON that the server writes.
``entries`` gives the entries of a listing from either one.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from ish.application.files import Files
from ish.application.freshness import REFRESHING, Freshness, not_refreshed
from ish.domain.chunk import Chunk
from ish.domain.stop import Stop
from ish.settings import Settings

if TYPE_CHECKING:
    from ish.application.about import About
    from ish.application.answer import Answer, AnswerBlock, AnswerCallback
    from ish.application.chat import Reading, Turn
    from ish.application.preview import Whole
    from ish.interfaces.copies import Opening


def joined(*texts: str | None) -> str | None:
    """Return each text of *texts* that is there as one, or None for none."""
    return " ".join(text for text in texts if text is not None) or None


@dataclass(frozen=True)
class Reach:
    """What a read of a tree reaches.

    *missing* is the text of a tree with no index, or None. *beside*
    says that a search still reads an indexed source beside the tree.
    *stale* says that a refresh of the index runs on a thread, so a read
    reaches the index as it was before the refresh. *failed* says why the
    last such refresh failed, or is None. *left* says why it left the index
    as it is, which is no failure, or is None. *unread* names each index that this
    ish cannot read, and that a read leaves out, or is None. *own_unread* says
    that no index of the tree itself is left to answer, or that its own is one
    of them. Another index, such as that of a source, can still answer. *freshness*
    is what ``freshness_of()`` gives for the indexes of the tree, or None when
    nobody can tell. An index that this ish must not write is in *left* alone.
    """

    missing: str | None = None
    beside: bool = False
    stale: bool = False
    failed: str | None = None
    unread: str | None = None
    left: str | None = None
    own_unread: bool = False
    freshness: Freshness | None = None

    @property
    def note(self) -> str | None:
        """Return the text a reply shows beside it, or None.

        The text of ``gaps`` comes first. A refresh that runs gives the text of
        *freshness*, or ``REFRESHING`` for a current index. A refresh that failed
        says why, and so does one that left the index as it is.
        """
        if self.missing is None and self.stale:
            return joined(self.gaps, self.aged or REFRESHING)
        if self.missing is None and self.failed not in (None, self.unread):
            return joined(self.gaps, not_refreshed(self.failed))
        return self.notice

    @property
    def notice(self) -> str | None:
        """Return what a front end says once a refresh ended, or None.

        The text of ``gaps`` comes first, then why the refresh left the index
        as it is, then how old the index is.
        """
        return joined(self.gaps, self.left, self.aged)

    @property
    def aged(self) -> str | None:
        """Return what *freshness* says of an index that is not current, or None.

        For a tree with no index, it is about a source beside the tree.
        """
        return None if self.freshness is None else self.freshness.text

    @property
    def gaps(self) -> str | None:
        """Return what an answer leaves out, or None for a full one.

        The text of a tree with no index comes first, then the indexes that
        no read opens.
        """
        return joined(self.missing, self.unread)

    @property
    def partial(self) -> bool:
        """Return True for an answer from the sources beside a tree with no index."""
        return self.missing is not None and self.beside

    @property
    def empty(self) -> bool:
        """Return True when a read of the tree reaches no index at all."""
        return self.missing is not None and not self.beside


@dataclass(frozen=True)
class Reread:
    """The lines of a source read again, as a kept chat names them.

    *text* is None when the session cannot read them, and *reason* then
    says why. *changed* is the time in seconds when the file last
    changed, or None when the session cannot tell. *language* is the
    language of the file, which colors the text. *path* is the path that
    the session read, and so the path that opens. It is None when the
    session read no text. *down* says the server did not answer, so the
    next read of another source would wait for the same failure.
    """

    text: str | None
    reason: str = ""
    changed: float | None = None
    language: str = ""
    path: Path | None = None
    down: bool = False


@runtime_checkable
class Session(Protocol):
    """Read one tree, here or on a server, and answer from it."""

    settings: Settings

    @property
    def place(self) -> str:
        """Return the place a chat of this session reads: a path or a URL."""
        ...

    @property
    def files(self) -> Files:
        """Return what names and reads the files of this session."""
        ...

    def ask(
        self,
        question: str,
        *,
        lang: Sequence[str] = (),
        under: str = "",
        type: Sequence[str] = (),
        label: Sequence[str] = (),
        on_step: "AnswerCallback | None" = None,
        brief: bool = False,
        turns: int | None = None,
        reading: "Reading | None" = None,
        on_block: "Callable[[AnswerBlock], None] | None" = None,
    ) -> "Answer":
        """Answer *question* from the chunks a search of the tree finds."""
        ...

    def reach(self) -> Reach:
        """Return what a read of the tree reaches, for a partial answer."""
        ...

    def prepare(self, brief: bool = False) -> None:
        """Build the language model of an answer, and the rerank model, now."""
        ...

    def models(self) -> tuple[str, ...]:
        """Return the models a chat may answer with, the one of the settings first."""
        ...

    def query_for(self, question: str, history: str, stop: Stop | None = None) -> str:
        """Return one search query for *question* of a chat, given its *history*.

        *stop* is the handle of a person, which ends the call of the model.
        """
        ...

    def title(self, turn: "Turn") -> str:
        """Return a short title of a chat whose first turn is *turn*, or empty."""
        ...

    def chat_store(self) -> Any:
        """Return the store of the chats of the user, or None when none are kept."""
        ...

    def entries(self, kind: str) -> list[dict[str, object]]:
        """Return each source, label, or type of the tree, as ``list`` gives it."""
        ...

    def described(self, line: str = "", **narrowing: Any) -> "About":
        """Return what the owners say of the tree, or of the part that *line* names.

        *line* is what a person types after ``/about``: a name, filter words, both,
        or neither. *narrowing* holds the filters of ``ask()``. Raise ``ValueError``
        for an unknown name.
        """
        ...

    def text_of(self, chunk: Chunk) -> str | None:
        """Return the text of *chunk*, or None."""
        ...

    def preview(self, chunk: Chunk, sent: str | None = None) -> str:
        """Return the text a front end shows of *chunk*.

        *sent* is a text of the chunk that the front end kept from a
        server. A session of a tree here reads the file instead.
        """
        ...

    def opening(self, chunk: Chunk, sent: str | None = None) -> "Opening":
        """Return where *chunk* opens, with *sent* as for ``preview``."""
        ...

    def whole(self, chunk: Chunk) -> "Whole":
        """Return the whole text of the file of *chunk*, or why it does not read.

        Read it as ``opening()`` does, so a window shows what Open would
        open. A document that is not text gives no text, and its
        ``document`` flag is set. A session of a tree here reads the file
        through its ``Files``, and a session of a server asks the server.
        """
        ...

    def reread(self, chunk: Chunk) -> Reread:
        """Read the lines of *chunk* again, as the index reads them now.

        *chunk* names a path and lines alone, as a source of a kept chat
        does. A session of a tree here reads the file, and a session of
        a server asks the server.
        """
        ...

    def link(self, chunk: Chunk) -> str:
        """Return a URL that opens *chunk*."""
        ...

    def credit_of(self, path: Path) -> str:
        """Return the credit that a text of *path* asks for, or "" for none.

        *path* is the path of a chunk of this session. The credit is one line
        that is safe to show. Every front end asks here, and shows it once
        wherever it shows a text of the source.
        """
        ...

    def page_of(self, chunk: Chunk) -> str:
        """Return the address of the web page that is the original of *chunk*, or "".

        ``opening()`` opens that page in place of a file. A front end asks here
        to name what Open does, and to send the address to a client. ``link()``
        gives the address of any other page too, which nothing opens.
        """
        ...

    def encodings_of(self, path: Path, chunk: Chunk | None = None) -> tuple[str, ...]:
        """Return the encodings to read *path* in, after UTF-8.

        Give the *chunk* whose text you show, because two indexes can hold the
        file and read it in two ways.
        """
        ...

    def kind_of(self, chunk: Chunk) -> str:
        """Return what *chunk* holds: code, doc, test, or config."""
        ...
