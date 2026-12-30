"""Show an answer as the model writes it, a block at a time.

The CLI, the line mode of a chat, and a conversation of a window use
it. Each gives the function that writes the text, and the CLI also
gives the function that renders it for a terminal.

Most of the wait for a full answer is the model writing it, 15 to 30 s
of it. A terminal shows the question and each block of the answer as
soon as the model has written it, numbered as the whole answer numbers
it, and the terms and the sources once the answer is whole. What the
terminal shows is the text the whole answer would be, so a copy of it
reads the same. A pipe gets the whole answer at its end, as before. The
text holds no control character of a source or of the model.
"""

from collections.abc import Callable

from ish.application.answer import Answer, AnswerBlock
from ish.application.files import Files
from ish.domain.chunk import Chunk
from ish.interfaces.format import (
    CreditOf,
    PageOf,
    answer_head,
    answer_tail,
    answer_text,
    block_lines,
    footnote,
    spaced,
)
from ish.interfaces.plain import plain, plain_line

# What a terminal shows when the whole answer does not start with the
# blocks it showed, such as after a follow-up search.
CHANGED = (
    "> The model searched again after the text above, and wrote the answer "
    "again. The whole answer follows."
)


class StreamedAnswer:
    """Show the blocks of one answer as they arrive, and then the rest of it."""

    def __init__(
        self,
        question: str,
        link: Callable[[Chunk], str],
        *,
        write: Callable[[str], None],
        render: Callable[[str], str] | None = None,
        footnotes: bool = True,
        files: Files | None = None,
        sources: bool = True,
        credit_of: CreditOf | None = None,
        page_of: PageOf | None = None,
    ) -> None:
        """Write each block through *write*, drawn by *render* when it is given.

        Mark citations as footnotes, or with *footnotes* False as ``[n]``,
        as a chat does. Name a file of a tree on a server through *files*.
        With *sources* False, leave the list of sources out of the end.
        Below the list, give each credit that *credit_of* knows of a source.
        Mark the link of each source that has a page by *page_of*.
        """
        self._question = question
        self._link = link
        self._write = write
        self._render = render
        self._footnotes = footnotes
        self._files = files
        self._sources = sources
        self._credit_of = credit_of
        self._page_of = page_of
        self._mark = footnote if footnotes else spaced
        self._numbers: dict[Chunk, int] = {}
        self._shown: list[AnswerBlock] = []
        # The sources of the answer in the order of their numbers, once
        # ``rest`` has written its end.
        self.cited: list[Chunk] = []

    @property
    def shown(self) -> bool:
        """Return True once a block of the answer has been shown."""
        return bool(self._shown)

    @property
    def opening(self) -> bool:
        """Return True while the table of ish is all that shows.

        The model has written nothing then, so a view still says what runs.
        """
        return all(block.own for block in self._shown)

    def links(self) -> dict[int, str]:
        """Return the link of each source numbered so far, by its number.

        Leave out a source with no link.
        """
        numbered = self.cited or list(self._numbers)
        found = {n: plain_line(self._link(c)) for n, c in enumerate(numbered, 1)}
        return {n: url for n, url in found.items() if url}

    def block(self, block: AnswerBlock) -> None:
        """Show *block*, after the heading when it is the first one."""
        if not self._shown:
            self._show(answer_head(self._question))
        self._show(block_lines(block, self._numbers, self._mark))
        self._shown.append(block)

    def rest(
        self, answer: Answer, kind_of: Callable[[Chunk], str] | None = None
    ) -> str:
        """Return the Markdown of *answer* that has to follow what was shown.

        Return the whole answer when nothing was shown. When the answer
        does not start with the blocks shown, say so, and return the whole
        answer after that.
        """
        if not self._shown:
            return self._whole(answer, kind_of)
        shown = len(self._shown)
        if not (answer.covered and list(answer.blocks[:shown]) == self._shown):
            return f"{CHANGED}\n\n{self._whole(answer, kind_of)}"
        lines: list[str] = []
        for block in answer.blocks[shown:]:
            lines += block_lines(block, self._numbers, self._mark)
        tail, self.cited = answer_tail(
            answer,
            self._numbers,
            self._link,
            kind_of=kind_of,
            footnotes=self._footnotes,
            files=self._files,
            sources=self._sources,
            credit_of=self._credit_of,
            page_of=self._page_of,
        )
        return plain("\n".join(lines + tail))

    def _whole(self, answer: Answer, kind_of: Callable[[Chunk], str] | None) -> str:
        text, self.cited = answer_text(
            answer,
            self._question,
            self._link,
            kind_of=kind_of,
            footnotes=self._footnotes,
            files=self._files,
            sources=self._sources,
            credit_of=self._credit_of,
            page_of=self._page_of,
        )
        return plain(text)

    def _show(self, lines: list[str]) -> None:
        """Write *lines* as one piece of the answer, drawn when a renderer is set."""
        text = plain("\n".join(lines))
        self._write(f"{self._render(text) if self._render else text}\n")
