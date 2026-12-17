"""Define the Definition value: one meaning of an acronym and where it is written."""

from dataclasses import dataclass

from ish.domain.chunk import Chunk


@dataclass(frozen=True, slots=True)
class Definition:
    """Hold one meaning of an acronym and the chunk that writes it."""

    short: str
    meaning: str
    chunk: Chunk
