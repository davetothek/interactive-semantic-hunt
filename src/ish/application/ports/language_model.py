"""Language model protocol definition.

Satisfied by adapters that write an answer to a question from a fixed
set of sources, and say which source supports each part of the answer.

The model sees only the sources it is given. An answer that the sources
do not support is not an answer, so a reply says whether the sources
covered the question at all.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ish.domain.stop import Stop

# Queries one step may ask for that ish runs. A model that asks for more
# has the rest dropped, so the instruction names this number.
SEARCHES_A_TURN = 3

# Words a quote holds at least. A quote of a name or two matches a
# source and proves nothing about a claim, so the instruction names this
# number and the check refuses a shorter quote.
MIN_QUOTE_WORDS = 4

# Words a quote holds at least when it holds a name or a value, such as a
# register or a number. A row of a table states a value in a few words:
# "0 : DMA burst" names a setting and its value in three words.
MIN_NAMED_QUOTE_WORDS = 2

# The most characters of the title of a chat. A list of chats shows a
# title on one line.
TITLE_CHARS = 80

# What a check found about one claim. A source writes a stated claim. An
# implied claim follows from the sources only through a step they do not
# write. No source supports an unsupported claim, so it is no fact.
STATED = "stated"
IMPLIED = "implied"
UNSUPPORTED = "unsupported"
VERDICTS = (STATED, IMPLIED, UNSUPPORTED)


class LanguageModelError(Exception):
    """Report that a language model cannot be built or did not answer."""


@dataclass(frozen=True, slots=True)
class Source:
    """Hold one text the model may cite.

    Attributes:
        id: Key the model cites the source by. Unique within one call.
        title: Short label for the source, such as its path and lines.
        text: The text the model reads.
    """

    id: str
    title: str
    text: str


@dataclass(frozen=True, slots=True)
class Quote:
    """Hold the words of a source that a part of an answer rests on.

    Attributes:
        source_id: Key of the source the words come from.
        text: The words, as the source writes them.
    """

    source_id: str
    text: str


@dataclass(frozen=True, slots=True)
class Passage:
    """Hold one part of an answer and the sources that support it.

    Attributes:
        text: The words of this part of the answer.
        source_ids: Keys of the sources this part cites. Empty for a part
            that cites nothing, such as a joining sentence.
        quotes: The words of each cited source that this part rests on.
        basis: What a check found: ``stated`` or ``implied``. Empty for a
            part no check read.
    """

    text: str
    source_ids: tuple[str, ...] = ()
    quotes: tuple[Quote, ...] = ()
    basis: str = ""


@dataclass(frozen=True, slots=True)
class Row:
    """Hold one row of a table in an answer, and the sources it rests on.

    *quotes* and *basis* mean what they mean for a ``Passage``.
    """

    cells: tuple[str, ...]
    source_ids: tuple[str, ...] = ()
    quotes: tuple[Quote, ...] = ()
    basis: str = ""


@dataclass(frozen=True, slots=True)
class Block:
    """Hold one part of the layout of an answer.

    Attributes:
        kind: ``summary`` for the short answer, ``prose`` for paragraphs,
            ``steps`` for a procedure, ``table`` for values that compare
            across rows, and ``gaps`` for what the sources leave open.
        heading: The heading of a section, or empty.
        passages: The text, in order. A step is one passage.
        columns: The column names of a table.
        rows: The rows of a table.
    """

    kind: str
    heading: str = ""
    passages: tuple[Passage, ...] = ()
    columns: tuple[str, ...] = ()
    rows: tuple[Row, ...] = ()


@dataclass(frozen=True, slots=True)
class Term:
    """Hold one acronym or abbreviation an answer uses, and what it stands for.

    Attributes:
        term: The acronym as the answer writes it, such as ``AE``.
        meaning: What it stands for, as a source writes it.
        source_ids: Keys of the sources that write the meaning.
    """

    term: str
    meaning: str
    source_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Reply:
    """Hold the answer a model wrote, and what it cost.

    Attributes:
        passages: The answer, in order.
        covered: False when the sources do not answer the question.
        input_tokens: Tokens the model read.
        output_tokens: Tokens the model wrote.
        searches: Queries the model asks to run before it answers. A reply
            that holds any is not an answer yet.
        blocks: The layout of the answer, when the model gave one. Every
            passage of the blocks is also in *passages*, in order, so a
            reader of the flat text misses no claim and no citation.
        terms: The acronyms the answer uses, as the model expanded them.
            The use case keeps only a meaning that a source writes.
        cost_usd: What the backend says the call cost, in US dollars, or 0
            when it does not say.
        reads: Rounds in which the model read files of the tree before it
            replied, or 0 for a model that reads none.
        cache_write_tokens: Of *input_tokens*, the tokens the backend
            wrote to its prompt cache. A write costs more than a token
            the backend reads once.
        cache_read_tokens: Of *input_tokens*, the tokens the backend read
            from its prompt cache. A read costs a tenth of a token the
            backend reads once.
    """

    passages: tuple[Passage, ...]
    covered: bool
    input_tokens: int = 0
    output_tokens: int = 0
    searches: tuple[str, ...] = ()
    blocks: tuple[Block, ...] = ()
    terms: tuple[Term, ...] = ()
    cost_usd: float = 0.0
    reads: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0


@dataclass(frozen=True, slots=True)
class Selection:
    """Hold the sources a model chose to read, and what choosing cost.

    Attributes:
        ids: Keys of the chosen sources, best first.
        input_tokens: Tokens the model read.
        output_tokens: Tokens the model wrote.
        cost_usd: What the backend says the call cost, in US dollars, or 0
            when it does not say.
    """

    ids: tuple[str, ...]
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


def fitted_title(text: str) -> str:
    """Return *text* as one line with no quotes around it, cut to ``TITLE_CHARS``.

    A backend fits the title a model wrote, and a chat fits the title of
    a fork, so each title of a list is one short line.
    """
    title = " ".join(text.split()).strip("\"'`")
    if len(title) > TITLE_CHARS:
        title = title[: TITLE_CHARS - 1].rstrip() + "…"
    return title


@dataclass(frozen=True, slots=True)
class Title:
    """Hold the title a model wrote for a chat, and what it cost.

    Attributes:
        text: The title: a few words on one line, no question, no quotes.
        input_tokens: Tokens the model read.
        output_tokens: Tokens the model wrote.
        cost_usd: What the backend says the call cost, in US dollars, or 0
            when it does not say.
    """

    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True, slots=True)
class Query:
    """Hold the search query a model wrote for a question, and what it cost.

    Attributes:
        text: The query, a question that stands alone.
        input_tokens: Tokens the model read.
        output_tokens: Tokens the model wrote.
        cost_usd: What the backend says the call cost, in US dollars, or 0
            when it does not say.
    """

    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True, slots=True)
class Claim:
    """Hold one claim of an answer for a check, with the words it rests on.

    Attributes:
        id: Key the check names the claim by. Unique within one call.
        text: The claim, as the answer writes it.
        quotes: The words of the sources that the claim rests on.
        context: For each quote, the text of its source around it. A quote
            alone loses what its sentence refers to, and a check that read
            only quotes refused claims that their sources state.
    """

    id: str
    text: str
    quotes: tuple[str, ...]
    context: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Verdicts:
    """Hold what a check found about each claim, and what the check cost.

    Attributes:
        verdicts: One of ``VERDICTS`` for each claim, in the order given.
        input_tokens: Tokens the model read.
        output_tokens: Tokens the model wrote.
        cost_usd: What the backend says the call cost, in US dollars, or 0
            when it does not say.
    """

    verdicts: tuple[str, ...]
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


# Take one block of an answer as soon as the model has written it.
OnBlock = Callable[[Block], None]


@runtime_checkable
class LanguageModel(Protocol):
    """Contract for answering a question from given sources.

    Each call of a turn takes *stop*, the handle of a person who may no
    longer wait. A backend registers how it ends its own request with
    ``stop.ends()``. The work then ends at once, and the call raises
    ``Stopped``. A call after the stop starts no request. ``title`` takes
    none, because it runs after the turn.
    """

    model_name: str
    """Name of the model that writes the answer."""

    def answer(
        self,
        question: str,
        sources: Sequence[Source],
        on_block: OnBlock | None = None,
        conversation: str = "",
        stop: Stop | None = None,
    ) -> Reply:
        """Answer *question* from *sources* only.

        Give *on_block* each block of the layout as the model writes it,
        in reading order, when the backend can stream. The reply holds
        every block again. A backend that cannot stream gives none.
        Raise ``LanguageModelError`` when the model does not answer.
        Never answer from knowledge outside *sources*.

        *conversation* names the calls that belong together, such as the
        turns of one answer or the questions of one chat. A backend that
        keeps a session may resume the session of the last call of the
        same conversation, and send only what that session does not hold.
        A call with no conversation starts fresh.
        """
        ...

    def step(
        self,
        question: str,
        sources: Sequence[Source],
        searched: Sequence[str],
        turns_left: int,
        on_block: OnBlock | None = None,
        notes: Sequence[str] = (),
        conversation: str = "",
        stop: Stop | None = None,
    ) -> Reply:
        """Answer from *sources*, or ask for more searches first.

        Return a reply with ``searches`` to have them run, and their
        results added to *sources* on the next call. *searched* holds the
        queries already run. With no turns left, answer, or say the
        sources do not cover the question. Give *on_block* each block as
        ``answer`` does. Give the model *notes* from ish beside the
        question, such as the claims a check found unsupported. Never
        answer from knowledge outside *sources*. *conversation* means
        what it means for ``answer``.
        """
        ...

    def check(self, claims: Sequence[Claim], stop: Stop | None = None) -> Verdicts:
        """Judge whether the quotes of each claim state it.

        Read each claim against its own quotes alone, with no knowledge
        from outside them. Return one verdict for each claim, in order.
        Raise ``LanguageModelError`` when the model does not reply.
        """
        ...

    def select(
        self,
        question: str,
        candidates: Sequence[Source],
        limit: int,
        stop: Stop | None = None,
    ) -> Selection:
        """Choose at most *limit* of *candidates* worth reading in full.

        Each candidate holds the start of a source, not all of it, so a
        wide search costs few tokens to sort. Raise ``LanguageModelError``
        when the model does not reply.
        """
        ...

    def query(self, question: str, history: str, stop: Stop | None = None) -> Query:
        """Write one search query for *question*, read in the light of *history*.

        *history* is the earlier turns of a chat. The query names what the
        question asks about, so it stands alone. Raise
        ``LanguageModelError`` when the model does not reply.
        """
        ...

    def title(self, turn: str) -> Title:
        """Write a short title for a chat whose first turn is *turn*.

        *turn* holds the first question and what its answer says. The
        title is a few words that name the subject, on one line, with no
        question form and no quotes, fitted by ``fitted_title()``. Raise
        ``LanguageModelError`` when the model does not reply.
        """
        ...
