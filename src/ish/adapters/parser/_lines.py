"""Give a parser the text of a run of lines, within a bound on one file.

A definition holds the text of each definition inside it, and each
definition on one line has that whole line as its text. The caps on size
and count act on the chunks a parser returns, so bound the text here,
while the parser builds it.
"""

from itertools import accumulate

from ish.application.ports.parser import PastBound
from ish.domain.text import split_lines

# How often the chunks of one file may repeat its text. A definition
# repeats in each one around it. Of 7,477 text files of eight public
# trees, the most is 3.5 times.
MAX_REPEATS = 16

# How many characters the chunks of a file may hold at any ratio, so a
# small file of deep nesting keeps each chunk. The most text in the
# chunks of one of those files is 1.7 million characters.
MAX_TEXT_CHARS = 64 * 1024 * 1024


class Lines:
    """Give the text and the size of a run of lines.

    Keep the count of the characters before each line, because each value
    asks for the size of its lines and nested values share them. Keep each
    text, because definitions on one line and the aliases of one value
    name the same lines, and count it once.
    """

    def __init__(self, source: str) -> None:
        self._lines = split_lines(source)
        self._before = [0, *accumulate(len(line) for line in self._lines)]
        self._texts: dict[tuple[int, int], str] = {}
        self._most = max(MAX_TEXT_CHARS, MAX_REPEATS * len(source))
        self._left = self._most

    def __len__(self) -> int:
        """Return the count of lines."""
        return len(self._lines)

    def size(self, first: int, last: int) -> int:
        """Return the count of characters from line *first* to line *last*."""
        # An empty value at the end of a file starts past its last line.
        end = len(self._lines)
        return self._before[min(last, end)] - self._before[min(first - 1, end)]

    def is_blank(self, number: int) -> bool:
        """Return True when line *number* holds nothing but spaces."""
        return not self._lines[number - 1].strip()

    def text(self, first: int, last: int) -> str:
        """Return the text from line *first* to line *last*.

        Raise ``PastBound`` when the texts of the file pass the bound.
        """
        text = self._texts.get((first, last))
        if text is None:
            self._left -= self.size(first, last)
            if self._left < 0:
                raise PastBound(
                    f"Its chunks hold more than {self._most} characters of "
                    "text, because a definition repeats the ones inside it"
                )
            text = "".join(self._lines[first - 1 : last])
            self._texts[first, last] = text
        return text
