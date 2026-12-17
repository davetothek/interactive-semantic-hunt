"""Read the chunks a search found, for a model that runs elsewhere.

A client that writes an answer with a model of its own needs what the
answer use case reads on one machine: the ranked chunks, the text of
each, and the meaning of the acronyms those texts use. The meanings come
from the glossary of the tree, which the client cannot build, because it
holds no file of the tree.
"""

from collections.abc import Callable, Sequence

from ish.application.glossary import Glossary, acronyms
from ish.application.ports.chunk_source import ChunkText, Sources
from ish.application.preview import read_lines
from ish.domain.chunk import Chunk
from ish.domain.match import Match


def read_sources(
    matches: Sequence[Match],
    read: Callable[[Chunk], str | None] = read_lines,
    glossary: Glossary | None = None,
    prefetch: Callable[[Sequence[Chunk]], None] | None = None,
) -> Sources:
    """Return *matches* with the text of each, and the acronyms they use.

    Name the chunks to *prefetch* first, so a tree on a server sends
    their files together. Read each chunk through *read*, and add what
    its text defines to *glossary*. Then look up each acronym the texts
    use, nearest to the chunks returned. Leave out an acronym that no
    text of the tree spells out. Sort the terms by name.
    """
    kept = Glossary() if glossary is None else glossary
    if prefetch is not None and matches:
        prefetch([chunk for chunk, _ in matches])
    chunks: list[ChunkText] = []
    for chunk, score in matches:
        text = read(chunk) or ""
        kept.add(chunk, text)
        chunks.append(ChunkText(chunk, score, text))
    near = [entry.chunk for entry in chunks]
    used = acronyms("\n".join(entry.text for entry in chunks))
    found = (kept.lookup(short, near) for short in used)
    terms = sorted(
        (definition for definition in found if definition is not None),
        key=lambda definition: definition.short.casefold(),
    )
    return Sources(tuple(chunks), tuple(terms))
