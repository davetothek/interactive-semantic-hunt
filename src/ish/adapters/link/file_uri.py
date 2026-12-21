"""Link a chunk to its file on the local disk."""

from collections.abc import Collection

from ish.domain.chunk import Chunk

DOCUMENT = "document"
"""The fragment of the link of a document that has no place.

A browser and the opener of a system ignore a fragment they do not
know, and the Neovim client reads it as a document to give to them.
"""


def fragment(chunk: Chunk, documents: Collection[str]) -> str:
    """Return ``#`` and the location of *chunk*.

    A text file gets its lines, such as ``#L12-27``. A document that is
    not text, a language of *documents*, gets its place, such as
    ``#page=4``. A document of more chunks than ``max_chunks`` is one
    chunk with no place, and its lines are no lines of the file, so its
    link names ``DOCUMENT``.
    """
    if chunk.is_document(documents) and chunk.place is None:
        return f"#{DOCUMENT}"
    return f"#{chunk.location.fragment()}"


class FileUri:
    """Return a ``file://`` URI with the location as its fragment.

    *documents* names each language whose parser reads a document that
    is not text.
    """

    def __init__(self, documents: Collection[str] = frozenset()) -> None:
        self._documents = documents

    def link(self, chunk: Chunk) -> str:
        return f"{chunk.path.as_uri()}{fragment(chunk, self._documents)}"
