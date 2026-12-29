"""Give what an owner can write of a source, for a test of each view.

Each text holds a mark that a view reads as Markdown: a block of code, a
citation, the definition of a footnote or a link, a cell, or an image.
"""

OWNER_WORDS = (
    "```",
    "~~~ x",
    "[^1]: a [1] `[2]` [^3]",
    "a | b |---|---|",
    "`x ~~~ [1] y [2]`",
    "[docs]: https://docs.example.com [docs]",
    "![x](https://docs.example.com/p.png) [y](https://docs.example.com)",
)
