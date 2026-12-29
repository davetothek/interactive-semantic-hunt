"""Give what an owner can write of a source, for a test of each view.

Each text holds a mark that a view reads as Markdown: a block of code, a
citation, the definition of a footnote or a link, a cell, or an image. A
character reference stands for the mark that it names.
"""

OWNER_WORDS = (
    "```",
    "~~~ x",
    "[^1]: a [1] `[2]` [^3]",
    "a | b |---|---|",
    "`x ~~~ [1] y [2]`",
    "[docs]: https://docs.example.com [docs]",
    "&#91;1&#93; &#x5b;2&#x5D; &lbrack;^3&rbrack; [&#94;4]",
    "![x](https://docs.example.com/p.png) [y](https://docs.example.com)",
)
