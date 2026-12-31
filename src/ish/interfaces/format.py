"""Shared presentation helpers for the CLI and TUI."""

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from ish.application.files import Files
from ish.application.preview import read_heads, read_lines
from ish.domain.chunk import Chunk
from ish.domain.location import LineRange
from ish.domain.text import CODE_SPAN, fenced_lines, fences, in_fence
from ish.interfaces.plain import plain, plain_line

if TYPE_CHECKING:
    # For the type checker alone. A line of a result needs no code of an answer.
    from ish.application.about import About
    from ish.application.answer import (
        Answer,
        AnswerBlock,
        AnswerPart,
        AnswerRow,
        AnswerTerm,
    )
    from ish.application.filters import Filters
    from ish.application.grep import Grepped

# Lines and characters of a chunk that the text shape shows under its
# result line. Enough for a heading and its first statements, so that a
# reader sees what the chunk says and not only what it is called.
EXCERPT_LINES = 12
EXCERPT_CHARS = 1_000

# The indent of an excerpt line, so a reader tells it from a result line.
EXCERPT_INDENT = "    "

# The line above an excerpt that is the part of a chunk that matched, so
# a reader knows the section holds more than the excerpt shows.
MATCHED = "(the part of this chunk that matched best; the chunk holds more)"

# What a part of an answer starts with when its sources imply it and do
# not state it, so a reader tells a conclusion from a fact.
INFERENCE = "Inference: "
# The same mark on a row of a table, after the citations of the row.
INFERENCE_ROW = " (inference)"

# What the line of the mark of an item says when the item opens with
# code and cites nothing.
CODE_LEAD = "Code:"

# The heading of the claims that failed the check.
UNCONFIRMED_HEADING = (
    "Unconfirmed: no quoted source states these, so they are no part of the answer"
)


def display_path(
    path: Path,
    base: Path | None = None,
    files: Files | None = None,
    *,
    openable: bool = True,
) -> Path:
    """Return *path* relative to *base*, or to the working directory, when possible.

    A server that answers for several callers names the directory each
    one asked about, because its own working directory means nothing to
    them. A caller that resolves the answer against that directory, as
    an editor does, then opens the right file.

    Name a file of a tree on a server from the name of the tree, as
    *files* knows it, such as ``specs/docs/a.adoc``. Its root on this
    machine is an empty directory, which tells a reader nothing. Name a
    file of a place on the disk too, unless the reader must be able to
    open the path: an editor, a picker, and a program that parses the
    path open what they get.
    """
    if files is not None:
        named = files.name_of(path)
        if named is not None and (not openable or files.mount_of(path)):
            return Path(named)
    try:
        return path.relative_to(base if base is not None else Path.cwd())
    except ValueError:
        return path


def format_chunk_line(
    chunk: Chunk,
    base: Path | None = None,
    files: Files | None = None,
    *,
    openable: bool = True,
) -> str:
    """Format one chunk in the plain scan output format."""
    shown = display_path(chunk.path, base, files, openable=openable)
    return f"{shown}{chunk.location.render()}  {chunk.kind}  {symbol_of(chunk)}"


# The Pygments lexer of a language Pygments has no lexer of its own for.
# AsciiDoc marks text much as Markdown does. An Office file and a PDF show
# their text.
LEXERS = {
    "asciidoc": "markdown",
    "docx": "text",
    "pptx": "text",
    "xlsx": "text",
    "pdf": "text",
}


def lexer_of(chunk: Chunk) -> str:
    """Return the Pygments lexer that highlights the text of *chunk*."""
    language = chunk.language or "text"
    return LEXERS.get(language, language)


def preview_title(chunk: Chunk, shown: Path) -> str:
    """Return the title of a preview: where the chunk is, and its language."""
    return plain_line(f"{shown}{chunk.location.render()} · {chunk.language or 'text'}")


def cell_width(text: str) -> int:
    """Return the cells *text* takes on a terminal.

    A wide character, such as a CJK one, takes two cells, and a combining
    mark takes none. Rich counts them. Import it here, because this module
    is on the path of a CLI query, and Rich costs about 61 ms to import.
    """
    from rich.cells import cell_len

    return cell_len(text)


def cut_left(text: str, width: int) -> str:
    """Return *text* in at most *width* cells, cut from the left with ``…``.

    A path keeps its file name and line, the part a reader looks for. Cut
    at a folder where one falls inside the kept part: ``…/deep/mod.py:1``.
    """
    if cell_width(text) <= width:
        return text
    if width <= 1:
        return "…"[: max(0, width)]
    kept = text
    while cell_width(kept) > width - 1:
        kept = kept[1:]
    slash = kept.find("/")
    if 0 < slash < len(kept) - 1:
        kept = kept[slash:]
    return f"…{kept}"


# Gives the credit of a path, "" for none: ``Session.credit_of``.
CreditOf = Callable[[Path], str]

# Gives the web page that is the original of a chunk, "" for none:
# ``Session.page_of``.
PageOf = Callable[[Chunk], str]

# The title of the link of a source whose original is a web page. The Neovim
# client reads it, and gives such a link to the browser.
PAGE_TITLE = "web page"

# What the line of a credit starts with, in every front end.
CREDIT = "Credit: "


def credit_lines(paths: Iterable[Path], credit_of: CreditOf | None) -> list[str]:
    """Return one line for each different credit of *paths*, in their order.

    A front end shows the lines once below the texts of *paths*, and
    nothing when no path has a credit.
    """
    if credit_of is None:
        return []
    found = dict.fromkeys(credit_of(path) for path in dict.fromkeys(paths))
    return [plain_line(f"{CREDIT}{credit}") for credit in found if credit]


def grep_reply(
    found: "Grepped",
    asked: str,
    *,
    base: Path,
    files: Files,
    credit_of: CreditOf | None = None,
    narrowed: str = "",
) -> str:
    """Return *found*, the lines that hold *asked*, in the shape that grep writes.

    A matching line is ``path:12:text``, a line around it ``path-11-text``, and
    ``--`` stands between two groups with such lines. Name a path as a search does.
    The last line gives the totals, and says what was not read. *narrowed* names the
    filters of the grep, as ``narrowed_by()`` does.
    """
    around = any(not line.hit for group in found.groups for line in group)
    lines: list[str] = []
    for group in found.groups:
        if around and lines:
            lines.append("--")
        for line in group:
            sign = ":" if line.hit else "-"
            path = display_path(line.path, base, files).as_posix()
            lines.append(f"{path}{sign}{line.number}{sign}{line.text}")
    paths = [group[0].path for group in found.groups]
    credits = credit_lines(paths, credit_of)
    return "\n".join([*lines, *credits, _grep_totals(found, asked, narrowed)])


def narrowed_by(given: "Filters", used: "Filters") -> str:
    """Return the words for the ``under`` and ``label`` that a grep applied.

    *given* is what the call gave, and *used* what the grep applied. Name a filter
    of the config without its value, because a config above the served tree can name
    a path outside it.
    """
    parts = [f"under {given.under!r}"] if given.under else []
    parts += [f"label {group!r}" for group in given.label]
    configured = ["under"] if used.under and not given.under else []
    configured += ["label"] if set(used.label) - set(given.label) else []
    parts += [f"the {name!r} option of the config" for name in configured]
    return " and ".join(parts)


def _grep_totals(found: "Grepped", asked: str, narrowed: str) -> str:
    """Return the last line of a grep: what it shows, and what it did not read.

    A model must tell "no file holds the text" from "no file that was read". ish
    knows of no file with a suffix that it does not index, and of no file that came
    after the last refresh. So speak only of the files that it reads.
    """
    from ish.application.grep import MAX_LINES, SECONDS

    apart = found.left or found.unread or found.unlisted or found.closed
    apart = apart or found.directories
    whole = not (apart or found.undecoded)
    shown = sum(line.hit for group in found.groups for line in group)
    if found.hits:
        said = [f"Lines shown: {shown}. Files that hold the text: {found.hits}."]
    elif not (found.read or found.no_text or apart):
        passes = f"passes {narrowed}" if narrowed else "is there for a grep"
        said = [f"Nothing was read, because no file {passes}."]
        said.append(f"This does not tell whether a file holds {asked!r}.")
    elif whole:
        where = f" and that passes {narrowed}" if narrowed else ""
        said = [f"No file that ish reads{where} holds {asked!r}."]
    else:
        said = [f"{asked!r} is not in the files that were read. Another can hold it."]
    if found.more:
        # A higher limit shows no more once the reply is full.
        higher = shown < MAX_LINES and not found.full
        limit = f"Give a higher limit, at most {MAX_LINES}, or narrow" if higher else ""
        said.append(
            "More lines hold it than this reply shows. "
            f"{limit or 'Narrow'} the call with under or label."
        )
    every = ", each text file of the index and each grepable file"
    every += f" that passes {narrowed}" if narrowed else ""
    said.append(f"Files read: {found.read}{every if whole and found.read else ''}.")
    if found.left:
        again = (
            "A later call can read further, because ish keeps the files that other "
            "servers send. Or narrow it"
            if found.further
            else "The same call would leave them again, so narrow it"
        )
        said.append(
            f"Files left: {found.left}, because ish starts no file after "
            f"{SECONDS:.0f} seconds. {again} with under or label."
        )
    if found.unread:
        said.append(f"Files that could not be read: {found.unread}.")
    if found.directories:
        said.append(f"Directories that could not be listed: {found.directories}.")
    if found.unlisted:
        said.append(
            "Sources that gave no list of their files outside the index: "
            f"{found.unlisted}. Send the call again in a minute to read those files."
        )
    if found.closed:
        said.append(f"Trees whose index ish cannot read: {found.closed}.")
    if found.undecoded:
        said.append(
            "Files in an encoding that the 'encodings' option does not name, which no "
            f"grep reads: {found.undecoded}."
        )
    if found.no_text > found.undecoded:
        said.append(
            "Files with no lines of text, such as a PDF, which no grep reads: "
            f"{found.no_text - found.undecoded}."
        )
    return " ".join(said)


def with_credits(text: str, credits: Sequence[str]) -> str:
    """Return *text*, which leaves ish, with each line of *credits* below it."""
    if not credits:
        return text
    return "\n".join([text.rstrip("\n"), "", *credits, ""])


def symbol_of(chunk: Chunk) -> str:
    """Return the chunk's name, or a marker when it has none."""
    return chunk.symbol or "<anonymous>"


# The characters of a summary line. A list row shows one line, so a
# longer one is cut.
SUMMARY_CHARS = 120

# The lines from the head of a chunk that a summary looks at. A
# docstring or a comment that tells what code does sits near its head.
SUMMARY_LINES = 12

# The marks that open a line comment, by language, longest first, so
# that `///` is taken whole before `//`. A language not here gets the
# first line of its text that holds a word.
LINE_MARKS = {
    "python": ("#",),
    "cpp": ("///", "//!", "//"),
    "systemverilog": ("///", "//"),
}

# The marks that open a block comment or a docstring, by language, and
# the mark that closes each.
BLOCK_MARKS = {
    "python": (('"""', '"""'), ("'''", "'''")),
    "cpp": (("/**", "*/"), ("/*!", "*/"), ("/*", "*/")),
    "systemverilog": (("/**", "*/"), ("/*", "*/")),
}

# The prefix a docstring of Python can carry: r or u. A bytes literal
# and an f-string are no docstring.
STRING_PREFIX = re.compile(r"^[rRuU]?(?=\"\"\"|''')")

# A string literal on one line, whose brackets open nothing.
STRING_LITERAL = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'")

# The mark of a directive of the preprocessor, by language. A directive
# is no head when code follows, and a comment inside a conditional block
# can describe code that is not compiled.
DIRECTIVE = {"cpp": "#", "systemverilog": "`"}
CONDITIONAL_OPEN = re.compile(r"^(?:#\s*if|`ifn?def\b)")
CONDITIONAL_CLOSE = re.compile(r"^(?:#\s*endif|`endif\b)")

# A comment that says nothing of the code: a shebang, a coding cookie,
# a modeline, a license tag, or a copyright line.
BOILERPLATE = re.compile(
    r"^(?:!|-\*-|vim?:|SPDX-|copyright\b|\(c\)|©|[@\\]file\b|.*\bcoding[:=])",
    re.IGNORECASE,
)

# The tag of Doxygen that opens a summary, which the summary drops.
BRIEF = re.compile(r"^[@\\](?:brief|short)\s+")


# The characters of a line that a summary reads. It shows at most
# ``SUMMARY_CHARS``, so a longer line costs nothing more to clean.
LINE_CHARS = 512

# The languages whose chunks are sections of prose under a heading.
PROSE_LANGUAGES = frozenset({"markdown", "asciidoc"})

# A line that opens or closes a fenced block of Markdown. AsciiDoc
# takes it too.
FENCE = re.compile(r"^(?:```|~~~)")

# A line that opens or closes a delimited block of AsciiDoc: a listing,
# a literal, a passthrough, a quote, a sidebar, a comment, an example,
# or a table. Markdown reads such a line as a rule or an underline.
ASCIIDOC_DELIMITER = re.compile(
    r"^(?:-{4,}|\.{4,}|\+{4,}|_{4,}|\*{4,}|/{4,}|={4,}|\|===)$"
)

# A line of a section that is no prose: a heading, a table row, an HTML
# comment, or an image.
NOT_PROSE = re.compile(r"^(?:#|\||<!--|!\[)")

# A line of AsciiDoc that is no prose: a heading, an attribute, an
# anchor, a comment, a block title, or a block macro such as `include::`.
ASCIIDOC_NOT_PROSE = re.compile(r"^(?:=|\[|:|//|\.[^.\s]|\w[\w-]*::\S)")

# An item of a description list of AsciiDoc: `term:: text`. The text is
# the prose. A term with no text has its text on the next line.
DESCRIPTION = re.compile(r"^.*?\S(?::{2,4}|;;)(?:\s+(.*))?$")

# The underline of a setext heading of Markdown.
SETEXT = re.compile(r"^(?:=+|-+)$")

# The mark of an item of a list, or of a quote, in Markdown or AsciiDoc.
LIST_MARK = re.compile(r"^(?:[-*+]|\d+\.|\.+|\*+|>)\s+")

# The label of an admonition of AsciiDoc, which the summary drops.
ADMONITION = re.compile(r"^(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION):\s+")


def summary_of(chunk: Chunk, text: str | None) -> str:
    """Return one line that says what *chunk* holds, or "" when none does.

    A list of results shows this line under the name, as it is written
    in the file, which is the text a search in the text shape returns.
    For code, take a docstring or a comment at the head of the chunk:
    before its first line of code, or right after the head of the
    definition. Take the head line when there is none. For a section,
    take the first line of prose under the heading. For any other
    language, take the first line that holds a word.
    """
    if not text:
        return ""
    cleaned = [_clean(line) for line in text.splitlines()[:SUMMARY_LINES]]
    lines = [line for line in cleaned if line]
    if chunk.language in PROSE_LANGUAGES:
        found = _prose(cleaned, asciidoc=chunk.language == "asciidoc")
    elif chunk.language in LINE_MARKS:
        found = _code(lines, chunk.language)
    else:
        found = next((line for line in lines if _worded(line)), "")
    return _cut(found)


def result_summaries(
    chunks: Sequence[Chunk],
    files: Files | None = None,
    encodings_of: Callable[[Path], Sequence[str]] = lambda _path: (),
    texts: Sequence[str | None] | None = None,
) -> list[str]:
    """Return the summary line of each of *chunks*, for a list of results.

    Take the text of a chunk from *texts* when the caller has it, from
    the chunk when it carries some, and from the head of the chunk in
    its file otherwise. Read each file once, and only the lines up to
    the last head it needs. Read no file of a tree on a server: a search
    would send a fetch for each result. A chunk of a slide or a page has
    no lines to read, so it gets no summary.
    """
    known = list(texts) if texts is not None else [None] * len(chunks)
    # The heads of each file, each read once, though several chunks of one
    # minified file all start at its first line.
    spans: dict[Path, dict[tuple[int, int], list[int]]] = {}
    for index, chunk in enumerate(chunks):
        if known[index] is None and chunk.text:
            known[index] = chunk.text
        if known[index] is not None or chunk.place is not None:
            continue
        if files is not None and files.virtual(chunk.path):
            continue
        head = (chunk.start_line, min(SUMMARY_LINES, _span(chunk)))
        spans.setdefault(chunk.path, {}).setdefault(head, []).append(index)
    summaries = [""] * len(chunks)
    for path, by_head in spans.items():
        texts_read = read_heads(path, list(by_head), encodings_of(path), files)
        for indexes, text in zip(by_head.values(), texts_read, strict=True):
            # One summary for each head: the chunks of a file share a language.
            summary = summary_of(chunks[indexes[0]], text)
            for index in indexes:
                summaries[index] = summary
    for index, (chunk, text) in enumerate(zip(chunks, known, strict=True)):
        if text is not None:
            summaries[index] = summary_of(chunk, text)
    return summaries


def _span(chunk: Chunk) -> int:
    """Return how many lines *chunk* covers."""
    return chunk.end_line - chunk.start_line + 1


def _clean(line: str) -> str:
    """Return *line* without control and format characters, such as U+202E."""
    line = plain(line[:LINE_CHARS].replace("\t", " "))
    if not line.isascii():
        line = "".join(c for c in line if unicodedata.category(c) not in ("Cc", "Cf"))
    return line.strip()


def _code(lines: list[str], language: str) -> str:
    """Return the docstring or comment at the head of code, else the head line."""
    mark = DIRECTIVE.get(language)
    index = 0
    # The conditional blocks open at *index*, and the first directive.
    depth = 0
    first = ""
    while index < len(lines):
        line = lines[index]
        if mark is not None and line.startswith(mark):
            first = first or line
            if CONDITIONAL_OPEN.match(line):
                depth += 1
            elif CONDITIONAL_CLOSE.match(line):
                depth = max(0, depth - 1)
            index += 1
            continue
        said, after = _comment(lines, index, language)
        if after == index:
            break
        if said and depth == 0:
            return said
        index = after
    if index >= len(lines):
        return first
    # A decorator belongs to the definition below it.
    while language == "python" and index < len(lines) - 1 and lines[index][0] == "@":
        index += 1
    head = lines[index]
    # The head runs on while a bracket stays open, as a signature of
    # several lines does.
    depth = 0
    while index < len(lines):
        depth += _depth(lines[index])
        index += 1
        if depth <= 0:
            break
    said, _ = _comments(lines, index, language)
    return said or head


def _comments(lines: list[str], index: int, language: str) -> tuple[str, int]:
    """Return the first useful text of the comments from *index* on.

    Return "" with it when the comments say nothing, and the index of
    the first line that is no comment.
    """
    while index < len(lines):
        said, after = _comment(lines, index, language)
        if after == index:
            return "", index
        if said:
            return said, after
        index = after
    return "", index


def _comment(lines: list[str], index: int, language: str) -> tuple[str, int]:
    """Read the comment that starts at *index*.

    Return its first useful text, and the index after it. Return the
    same index when the line opens no comment.
    """
    line = STRING_PREFIX.sub("", lines[index], count=1)
    for opener, closer in BLOCK_MARKS.get(language, ()):
        if not line.startswith(opener):
            continue
        rest = line[len(opener) :]
        while True:
            closed = closer in rest
            said = _words(rest.split(closer)[0].lstrip("*#/ "))
            index += 1
            if said or closed or index >= len(lines):
                # Step over the rest of the block, so the code after it is next.
                while not closed and index < len(lines):
                    closed = closer in lines[index]
                    index += 1
                return said, index
            rest = lines[index]
    for mark in LINE_MARKS.get(language, ()):
        if line.startswith(mark):
            rest = line[len(mark) :]
            # A run of slashes is one mark. A `#!` is a shebang, which
            # the boilerplate test reads by its `!`.
            return _words(rest.lstrip("/!") if mark[0] == "/" else rest), index + 1
    return "", index


def _words(text: str) -> str:
    """Return the text of a comment, or "" when it says nothing of the code."""
    text = BRIEF.sub("", text.strip())
    if not _worded(text) or BOILERPLATE.match(text):
        return ""
    return text


def _worded(text: str) -> bool:
    """Return True when *text* holds a letter or a digit, not marks alone."""
    return any(character.isalnum() for character in text)


def _depth(line: str) -> int:
    """Return how many round and square brackets *line* leaves open.

    A bracket inside a string literal opens nothing.
    """
    line = STRING_LITERAL.sub("", line)
    return line.count("(") + line.count("[") - line.count(")") - line.count("]")


def _prose(lines: list[str], *, asciidoc: bool) -> str:
    """Return the first line of prose of a section, outside each block.

    *lines* keeps its blank lines, because a blank line ends a paragraph
    and tells the underline of a heading from a rule.
    """
    inside: re.Pattern[str] | None = None
    for index, line in enumerate(lines):
        if not line:
            continue
        if inside is not None:
            if inside.match(line):
                inside = None
            continue
        if FENCE.match(line):
            inside = FENCE
            continue
        if asciidoc and ASCIIDOC_DELIMITER.match(line):
            inside = re.compile(f"^{re.escape(line)}$")
            continue
        if NOT_PROSE.match(line) or not _worded(line):
            continue
        if asciidoc:
            if ASCIIDOC_NOT_PROSE.match(line):
                continue
            described = DESCRIPTION.match(line)
            if described is not None:
                text = described.group(1) or ""
                if _worded(text):
                    return text
                continue
        elif index + 1 < len(lines) and SETEXT.match(lines[index + 1]):
            continue  # the text of a setext heading
        return ADMONITION.sub("", LIST_MARK.sub("", line))
    return ""


def _cut(text: str) -> str:
    """Return *text* in at most ``SUMMARY_CHARS`` characters, cut with ``…``."""
    if len(text) <= SUMMARY_CHARS:
        return text
    return text[: SUMMARY_CHARS - 1].rstrip() + "…"


def format_result_line(
    chunk: Chunk,
    score: float,
    base: Path | None = None,
    files: Files | None = None,
    *,
    openable: bool = True,
) -> str:
    """Format one ranked search result."""
    line = format_chunk_line(chunk, base, files, openable=openable)
    return f"[{score:.2f}] {line}"


def format_grep_line(
    chunk: Chunk,
    score: float | None = None,
    base: Path | None = None,
    files: Files | None = None,
) -> str:
    """Format a result the way a grep-driven editor expects.

    ``path:line:column:text`` is what an editor picker parses to open a
    file at a position and to preview it, so emitting it directly saves
    every caller from parsing the human format.
    """
    prefix = f"[{score:.2f}] " if score is not None else ""
    return (
        f"{display_path(chunk.path, base, files)}:{chunk.start_line}:1:"
        f"{prefix}{chunk.kind}  {symbol_of(chunk)}"
    )


def render(
    chunk: Chunk,
    shape: str,
    score: float | None = None,
    *,
    base: Path | None = None,
    files: Files | None = None,
    text: str | None = None,
    matched: bool = False,
    openable: bool = True,
    terminal: bool = False,
) -> str:
    """Render one chunk in the shape the caller asked for.

    Accept a score for a ranked result and none for a plain listing, so
    every interface formats a line through this one function. Write the
    path from *base* when one is given, and from the working directory
    otherwise. The text shape shows *text* when it is given, the text of
    the file otherwise. With *matched*, *text* is the part of the chunk
    that matched the query, and the excerpt says so. Name a file of a
    tree on a server, and read it, through *files*. A person reads the
    line and text shapes when *openable* is False, so they name a file
    of a place too. The grep shape is for an editor, and stays openable.

    Give the exact text, so a program opens the path that it reads. With
    *terminal*, take the control characters out, for a terminal that
    shows the text.
    """
    if shape == "grep":
        line = format_grep_line(chunk, score, base, files)
    elif score is None:
        line = format_chunk_line(chunk, base, files, openable=openable)
    else:
        line = format_result_line(chunk, score, base, files, openable=openable)
    if terminal:
        line = plain_line(line)
    if shape != "text":
        return line
    excerpt = format_excerpt(chunk, text, matched, files)
    return f"{line}\n{plain(excerpt) if terminal else excerpt}"


def format_excerpt(
    chunk: Chunk,
    text: str | None = None,
    matched: bool = False,
    files: Files | None = None,
) -> str:
    """Return the start of the text of *chunk*, indented under its result line.

    A heading or a name tells where a chunk is, not what it says. The
    excerpt gives a reader the words to check before a claim. Show
    *text* when it is given, and the lines of the file otherwise. Name a
    part that matched as such. Mark a cut excerpt, and say when the text
    cannot be read, so that a reader never takes a part for the whole.
    """
    if text is None:
        text = read_lines(chunk, files=files)
    if text is None:
        return f"{EXCERPT_INDENT}(The text of this chunk cannot be read.)"
    lines = text.strip("\n").splitlines()
    if not lines:
        return f"{EXCERPT_INDENT}(This chunk holds no text.)"
    shown: list[str] = []
    room = EXCERPT_CHARS
    cut = len(lines) > EXCERPT_LINES
    for line in lines[:EXCERPT_LINES]:
        if room <= 0:
            cut = True
            break
        shown.append(line[:room])
        cut = cut or len(line) > room
        room -= len(line)
    excerpt = "\n".join(f"{EXCERPT_INDENT}{line}".rstrip() for line in shown)
    if matched:
        excerpt = f"{EXCERPT_INDENT}{MATCHED}\n{excerpt}"
    if cut:
        excerpt = f"{excerpt}\n{EXCERPT_INDENT}(more text follows)"
    return excerpt


def format_selection(
    chunk: Chunk, files: Files | None = None, *, openable: bool = True
) -> str:
    """Format a selected chunk as an editor-friendly ``path:line`` locator.

    Give the exact path. A caller that shows it on a terminal cleans it.
    """
    shown = display_path(chunk.path, files=files, openable=openable)
    return f"{shown}:{chunk.start_line}"


# What an answer says when the documents do not cover the question, and
# the sentence that leads into the list of the closest sources.
NOT_COVERED = "The documents do not answer this."
CLOSEST_LEAD = "The closest sources:"
NOT_COVERED_TEXT = f"{NOT_COVERED} {CLOSEST_LEAD}"

# The headings of the list of sources of an answer, and of the closest
# sources of a question that the documents do not cover. A window that
# lists the sources beside an answer leaves them out of the text.
SOURCES_HEADING = "## Sources"
CLOSEST_SOURCES = "Closest sources"
CLOSEST_HEADING = f"## {CLOSEST_SOURCES}"
SOURCES_HEADINGS = (SOURCES_HEADING, CLOSEST_HEADING)


def bracket(number: int) -> str:
    """Mark a citation as ``[n]``, for plain text and for JSON."""
    return f"[{number}]"


def footnote(number: int) -> str:
    """Mark a citation as a Markdown footnote, `` [^n]``, after a space.

    Two plain markers side by side, ``[1][2]``, read in Markdown as a
    reference link. A footnote marker links to its definition instead.
    The space keeps a marker off the word before it and off the marker
    before it, which some renderers join into one.
    """
    return f" [^{number}]"


def spaced(number: int) -> str:
    """Mark a citation as `` [n]``, after a space, for a reply of a chat.

    A space keeps a marker off the word before it and off the marker
    before it, so Markdown reads ``[1] [2]`` as two markers and not as a
    reference link. The sources are a numbered list, which no marker
    links to.
    """
    return f" [{number}]"


# A code span of Markdown, or a citation as ``footnote`` and ``spaced``
# write it: `` [^n]`` or `` [n]``, after a space or at the start of a
# line, and not the text of a link. A bracket right after a word, as in
# ``x[2]``, is an index and no citation.
_CITATION = re.compile(rf"({CODE_SPAN})|(?<!\S)\[\^?(?P<number>\d+)\](?!\()")


@dataclass(frozen=True, slots=True)
class Citation:
    """Where a citation is in a text: its first character, its end, and its number."""

    start: int
    end: int
    number: int


def citations(text: str) -> list[Citation]:
    """Return each citation of *text* outside a code span and a fenced block, in order.

    An answer rendered on a terminal, the chat window of the TUI, and
    the Chat view of the GUI find a citation here, so each marks the
    same brackets.
    """
    found = fences(text)
    return [
        Citation(m.start(), m.end(), int(m["number"]))
        for m in _CITATION.finditer(text)
        if m["number"] is not None and not in_fence(m.start(), found)
    ]


def mark_citations(text: str, mark: Callable[[int], str]) -> str:
    """Return *text* with each citation outside code as *mark* of its number.

    A code span and a fenced block stay as they are.
    """
    found = fences(text)

    def marked(m: re.Match[str]) -> str:
        if m[1] or in_fence(m.start(), found):
            return m[0]
        return mark(int(m["number"]))

    return _CITATION.sub(marked, text)


def number_citations(
    answer: "Answer",
    numbers: dict[Chunk, int] | None = None,
    mark: Callable[[int], str] = bracket,
) -> tuple[str, list[Chunk]]:
    """Return the answer text with numbered citations, and the cited chunks.

    Number each cited chunk once, in the order the answer first cites
    it, and mark each part of the text with the numbers it cites. Chunk
    *n* of the list is citation ``[n]``. Continue *numbers* when given,
    so a layout of several blocks numbers its citations once, in order.
    Write no mark and no text on the line of a fence, so each fenced
    block of the answer opens and closes where its part says.
    """
    numbers = {} if numbers is None else numbers
    text = ""
    for part in answer.parts:
        marks = "".join(
            mark(numbers.setdefault(c, len(numbers) + 1)) for c in part.cites
        )
        # Keep the markers on the claim they cite: a part that ends a
        # paragraph ends in newlines, and the markers go before them.
        body = part.text.rstrip()
        ending = part.text[len(body) :]
        if _implied(part):
            body = _inferred(body)
        text = _spliced(text, f"{_after(body, marks)}{ending}")
    return text.strip(), list(numbers)


def _spliced(text: str, piece: str) -> str:
    """Return *text* with the next part of an answer, *piece*, after it.

    A model may split sentences into parts with no space between them.
    Add one, but never before punctuation that ends a clause. Put a
    fence on a line of its own: start a new line after a block of code,
    and before a part that opens with one.
    """
    if not (text and piece):
        return f"{text}{piece}"
    if fenced_lines(text)[-1] or fenced_lines(piece)[0]:
        if text.endswith("\n") or piece.startswith("\n"):
            return f"{text}{piece}"
        return f"{text.rstrip(' ')}\n{piece.lstrip(' ')}"
    if not text[-1].isspace() and not piece[0].isspace() and piece[0] not in ".,;:!?)":
        return f"{text} {piece}"
    return f"{text}{piece}"


def _after(text: str, tail: str) -> str:
    """Return *text* with *tail*, such as the marks of a claim, after it.

    When *text* ends in a line of code, start *tail* on a line of its
    own, so the block closes and *tail* stays out of it.
    """
    if tail and fenced_lines(text)[-1]:
        return f"{text}\n{tail.lstrip()}"
    return f"{text}{tail}"


def _item(text: str, tail: str) -> str:
    """Return the text of an item of a list: *text* with *tail* after it.

    An item that opens with code writes *tail* on the line of its mark,
    or ``CODE_LEAD`` when *tail* is empty, and the block below it. A
    mark alone on its line, or a fence on the line of the mark, breaks
    the list in markdown2.
    """
    if fenced_lines(text)[0]:
        return f"{tail.lstrip() or CODE_LEAD}\n{text}"
    return _after(text, tail)


def _before(head: str, text: str) -> str:
    """Return *head*, such as the number of a step, with *text* after it.

    When *text* opens with a fence, end *head* with a newline, because a
    fence after other text on its line opens no block.
    """
    if fenced_lines(text)[0]:
        return f"{head.rstrip()}\n{text}"
    return f"{head}{text}"


# Columns an answer wraps to. A heading stays on one line, and a link is
# never broken, so those two may run past it.
WIDTH = 80


def format_answer(
    answer: "Answer",
    question: str,
    link: Callable[[Chunk], str],
    base: Path | None = None,
    kind_of: Callable[[Chunk], str] | None = None,
    files: Files | None = None,
    credit_of: CreditOf | None = None,
    page_of: PageOf | None = None,
) -> str:
    """Format an answer as Markdown that a person reads from the top down.

    See ``answer_text``, which also returns the sources in the order of
    their numbers.
    """
    return answer_text(
        answer,
        question,
        link,
        base,
        kind_of,
        files=files,
        credit_of=credit_of,
        page_of=page_of,
    )[0]


def answer_text(
    answer: "Answer",
    question: str,
    link: Callable[[Chunk], str],
    base: Path | None = None,
    kind_of: Callable[[Chunk], str] | None = None,
    *,
    footnotes: bool = True,
    files: Files | None = None,
    sources: bool = True,
    credit_of: CreditOf | None = None,
    page_of: PageOf | None = None,
) -> tuple[str, list[Chunk]]:
    """Return an answer as Markdown, and its sources in the order of their numbers.

    Open with the short answer. Give each part of the question its own
    section, a procedure as numbered steps, and registers or values as a
    table. Gather what the sources leave open in one block, so a reader
    sees what is not settled. Wrap text to ``WIDTH`` columns; a table, a
    link, and a directory stay whole. List each source as a link with its
    file name and lines, and below it what kind of file it is, its
    heading, and its directory. Name the acronyms the answer uses, and
    what each stands for, before the sources. End the list with each credit
    that *credit_of* gives of a source. For a question the
    documents do not cover, list the closest sources. The link of a source
    that has a page by *page_of* has ``PAGE_TITLE``. With *footnotes*
    False, mark a citation as `` [n]`` and list the sources as a numbered
    list, as a chat shows them.
    """
    mark = footnote if footnotes else spaced
    numbers: dict[Chunk, int] = {}
    lines = answer_head(question)
    if answer.covered and answer.blocks:
        for block in answer.blocks:
            lines += block_lines(block, numbers, mark)
    elif answer.covered:
        text, _ = number_citations(answer, numbers, mark=mark)
        for paragraph in _paragraphs(text):
            lines += [_fill(paragraph), ""]
    lines += unconfirmed_lines(answer)
    tail, cited = answer_tail(
        answer,
        numbers,
        link,
        base,
        kind_of,
        footnotes=footnotes,
        files=files,
        sources=sources,
        credit_of=credit_of,
        page_of=page_of,
    )
    return "\n".join(lines + tail), cited


def unconfirmed_lines(answer: "Answer") -> list[str]:
    """Return the claims that failed the check, each with its reason and sources.

    Name each source by its place rather than by a number, because a claim
    here is no part of the answer and its sources need not be.
    """
    if not answer.unconfirmed:
        return []
    lines = [f"> **{UNCONFIRMED_HEADING}**", ">"]
    for part in answer.unconfirmed:
        places = ", ".join(f"{c.path.name}{c.location.render()}" for c in part.cites)
        cited = f" Cites {places}." if places else ""
        text = _item(part.text.strip(), f" ({part.note}.){cited}")
        lines += _fill(text, "> - ", ">   ").split("\n")
    return [*lines, ""]


def answer_head(question: str) -> list[str]:
    """Return the lines an answer starts with: the question as its heading."""
    return [f"# {_one_line(question)}", ""]


def block_lines(
    block: "AnswerBlock", numbers: dict[Chunk, int], mark: Callable[[int], str]
) -> list[str]:
    """Return the lines of one block of an answer, numbering new citations.

    The numbers continue *numbers*, so blocks written one by one number
    their citations as the whole answer does.
    """
    return [*_render(block, numbers, mark), ""]


def answer_tail(
    answer: "Answer",
    numbers: dict[Chunk, int],
    link: Callable[[Chunk], str],
    base: Path | None = None,
    kind_of: Callable[[Chunk], str] | None = None,
    *,
    footnotes: bool = True,
    files: Files | None = None,
    sources: bool = True,
    credit_of: CreditOf | None = None,
    page_of: PageOf | None = None,
) -> tuple[list[str], list[Chunk]]:
    """Return the lines after the text of an answer, and its sources by number.

    Name the acronyms and list the sources of a covered answer, with the
    numbers its text gave them in *numbers*. For a question the documents
    do not cover, list the closest sources. Give each credit that
    *credit_of* knows of a source once, as a paragraph below the list. Mark
    the link of each source that has a page by *page_of*. End with the
    follow-up searches.
    With *sources* False, leave the lists of sources out, for a window
    that shows them beside the answer. The sources are still returned.
    """
    mark = footnote if footnotes else spaced
    lines: list[str] = []
    if answer.covered:
        lines += _render_terms(answer.terms, numbers, mark)
        cited = list(numbers)
        # The table that ish wrote cites nothing, so alone it has no list.
        if sources and (cited or answer.own is None):
            lines += [SOURCES_HEADING, ""]
    else:
        cited = list(answer.sources)
        lines += [_fill(NOT_COVERED_TEXT, "> "), ""]
        if sources:
            lines += [CLOSEST_HEADING, ""]
    # A footnote definition for a cited source, so each marker links to
    # it. A closest source is cited by nothing, so it is a plain list, as
    # each source is when the markers are no footnotes.
    defined = answer.covered and footnotes
    for n, chunk in enumerate(cited if sources else [], 1):
        marker = f"[^{n}]: " if defined else f"{n}. "
        place = f"{chunk.path.name}{chunk.location.render()}"
        title = PAGE_TITLE if page_of is not None and page_of(chunk) else ""
        lines.append(f"{marker}{_linked(place, link(chunk), title)}")
        # A footnote continues on lines indented by four spaces.
        indent = "    " if defined else " " * len(marker)
        about = [kind_of(chunk)] if kind_of else []
        # A heading path joins its levels with " > ". A wrapped line that
        # starts with ">" is a quote in Markdown, so a source line writes
        # the separator as " › ".
        heading = symbol_of(chunk).replace(" > ", " › ")
        lines.append(_fill(" · ".join([*about, heading]), indent))
        # A directory does not wrap: a path broken over two lines no longer
        # pastes into a shell.
        directory = display_path(
            chunk.path.parent, base, files, openable=False
        ).as_posix()
        lines.append(f"{indent}{directory}/")
    if sources:
        lines += _credit_paragraphs(cited, credit_of)
    if answer.searches:
        lines += ["", "## Follow-up searches", ""]
        lines += [_fill(query, "- ", "  ") for query in answer.searches]
    return lines, cited


def _credit_paragraphs(cited: Sequence[Chunk], credit_of: CreditOf | None) -> list[str]:
    """Return each credit of *cited* as a paragraph of Markdown below a list.

    Do not wrap it, so its URL pastes whole.
    """
    credits = credit_lines((chunk.path for chunk in cited), credit_of)
    return [line for credit in credits for line in ("", credit)]


def flat_text(answer: "Answer") -> tuple[str, list[Chunk]]:
    """Return an answer as one text with ``[n]`` markers, and the cited chunks.

    The text has no layout, but for the table that ish wrote of a whole
    tree, which comes first.
    """
    text, cited = number_citations(answer)
    return _below_own(answer, text), cited


def _below_own(answer: "Answer", text: str) -> str:
    """Return *text* below the table that ish wrote for *answer*, when it has one.

    A form that shows the short answer alone, or the claims alone, calls
    it. The table answers the question, so no form leaves it out.
    """
    if answer.own is None:
        return text
    own = "\n".join(_render(answer.own, {}, spaced))
    return f"{own}\n\n{text}" if text else own


def format_about(about: "About") -> str:
    """Return what ``/about`` of every chat shows, as Markdown.

    Show the doc that ``describe()`` chose, then the groups of sources, then the
    table of the parts with their counts, as an answer about the whole tree has it.
    The summary of the tree comes first when the doc is that of one part alone.
    A filter leaves the doc of the whole tree out, so then say nothing of a doc that
    is not there. The age of the index comes last.
    """
    from ish.application.about import shown
    from ish.application.freshness import of_age
    from ish.application.overview import code_of, owner_words, table

    held = about.held
    shows = []
    if not about.doc or about.of != about.name:
        sentence = owner_words(held.about)
        if sentence:
            shows.append(sentence)
        elif about.name or not held.narrowed:
            place = code_of(about.name) if about.name else "this tree"
            shows.append(f"No doc says what {place} holds.")
    if about.doc and about.of != about.name:
        shows.append(f"Each chunk that passes is in {code_of(about.of)}.")
    if about.doc:
        shows.append(shown(about.doc.text))
    if about.doc.cut:
        shows.append("The doc is longer. This is the start of it.")
    groups = [
        f"- {code_of(group.name)} ({group.chunks:,} chunks): {owner_words(group.about)}"
        for group in about.groups
        if group.about and group.under.strip("/") != about.of
    ]
    if groups:
        shows += ["These sources belong together:", "\n".join(groups)]
    parts = table(replace(held, about=""))
    if parts is not None:
        shows.append("\n".join(_render(parts, {}, spaced)))
    elif held.narrowed:
        shows.append("No chunk passes the filters.")
    else:
        shows.append("The index holds no chunk of it.")
    if about.checked:
        shows.append(of_age(owner_words(about.checked)))
    return "\n\n".join(shows)


def format_brief(answer: "Answer") -> str:
    """Return the short answer alone, as plain text with no citations.

    A brief answer is for a reader who wants the fact and not the proof,
    such as a prompt or a script. The same question without brevity
    gives the sources. For a question the documents do not cover, say
    so in one line. Keep the table that ish wrote of a whole tree above it.
    """
    if not answer.covered:
        return NOT_COVERED_TEXT.split(".")[0] + "."
    summary = next((b for b in answer.blocks if b.kind == "summary"), None)
    parts = summary.parts if summary else answer.parts
    text = number_citations(_of_parts(parts), mark=_unmarked)[0]
    return _below_own(answer, _fill(text))


def format_chat(
    answer: "Answer",
    question: str,
    link: Callable[[Chunk], str],
    *,
    brief: bool,
    kind_of: Callable[[Chunk], str] | None = None,
    files: Files | None = None,
    sources: bool = True,
    credit_of: CreditOf | None = None,
) -> tuple[str, list[Chunk]]:
    """Return one reply of a chat as Markdown, and its sources by number.

    With *sources* False, leave the list of sources out of the text, for
    a window that lists them beside the reply.

    Mark a citation as `` [n]``, and list the sources as a numbered list
    of links. A brief reply is the short answer and one item for each
    source it cites, so a short reply stays checkable, with the credits of
    these sources. The table that ish wrote of a whole tree stays above
    it. A full reply is
    the answer as ``answer_text`` writes it. A question the sources do
    not cover says so in one line.
    """
    if not answer.covered:
        lines = [NOT_COVERED_TEXT.split(".")[0] + ".", "", *unconfirmed_lines(answer)]
        return "\n".join(lines).rstrip(), []
    if not brief:
        return answer_text(
            answer,
            question,
            link,
            kind_of=kind_of,
            footnotes=False,
            files=files,
            sources=sources,
            credit_of=credit_of,
        )
    summary = next((b for b in answer.blocks if b.kind == "summary"), None)
    parts = summary.parts if summary else answer.parts
    text, cited = number_citations(_of_parts(parts), mark=spaced)
    lines = [_below_own(answer, _fill(text))]
    if cited and sources:
        lines.append("")
        for n, c in enumerate(cited, 1):
            shown = display_path(c.path, files=files, openable=False)
            place = f"{shown}{c.location.render()}"
            lines.append(f"{n}. {_linked(place, link(c))}")
        lines += _credit_paragraphs(cited, credit_of)
    return "\n".join(lines), cited


# The stages of an answer as a reader names them, in the order they run.
_STAGES = (
    ("searching", "search"),
    ("reading", "read"),
    ("choosing", "rerank"),
    ("writing", "answer"),
    ("following", "follow-up"),
    ("checking", "check"),
)


def answer_usage(answer: "Answer") -> dict[str, object]:
    """Return what an answer cost, as the data a server replies with.

    The keys are the ones the ``ask`` tool sends, and the ones
    ``format_usage`` reads.
    """
    return {
        "model": answer.model,
        "input_tokens": answer.input_tokens,
        "output_tokens": answer.output_tokens,
        "rerank_model": answer.rerank_model,
        "rerank_input_tokens": answer.rerank_input_tokens,
        "rerank_output_tokens": answer.rerank_output_tokens,
        "turns": answer.turns,
        "searches": list(answer.searches),
        "check_model": answer.check_model,
        "check_input_tokens": answer.check_input_tokens,
        "check_output_tokens": answer.check_output_tokens,
        "claims_checked": answer.claims_checked,
        "reads": answer.reads,
        "unconfirmed": len(answer.unconfirmed),
        "timings": {stage: round(seconds, 3) for stage, seconds in answer.timings},
        "seconds": round(answer.seconds, 3),
        "cost_usd": round(answer.cost_usd, 6),
    }


def format_usage(usage: Mapping[str, object], versions: str = "") -> str:
    """Return a table of where the seconds and tokens of an answer went.

    Give one row to each stage that ran: its time, and for the rerank and
    the answer the model and its tokens. End with the total. A stage with
    a model and no time gets its tokens alone. Close with *versions*,
    after a blank line, when it is given.
    """
    timings = usage.get("timings")
    timings = timings if isinstance(timings, Mapping) else {}
    rows = []
    for stage, label in _STAGES:
        model, read, wrote = _row(stage, usage)
        if stage in timings or model:
            spent = f"{_seconds(timings[stage]):.1f} s" if stage in timings else ""
            rows.append([label, spent, model, read, wrote])
    seconds = usage.get("seconds")
    cost = usage.get("cost_usd")
    # What claude says the answer would cost at the prices of the API.
    priced = f"about ${cost:.4f}" if isinstance(cost, (int, float)) and cost else ""
    if isinstance(seconds, (int, float)):
        rows.append(["total", f"{_seconds(seconds):.1f} s", priced, "", ""])
    tokens = any(row[3] or row[4] for row in rows)
    header = ["stage", "time", "model" if any(r[2] for r in rows) else "", "", ""]
    if tokens:
        header[3:] = ["in", "out"]
    table = [header, *rows]
    widths = [max(len(row[n]) for row in table) for n in range(5)]
    lines = [_aligned(row, widths) for row in table]
    if versions:
        lines += ["", versions]
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class SourceLine:
    """One source of an answer, as a line of a terminal names it.

    *path* is the file as a person reads it, and *where* the place in
    it: ``:12`` for the first line, or a fragment such as ``#page=3``.
    *symbol* is the symbol, or the last level of a heading, and empty
    for a chunk with no name. *kind* is the type, and empty when no type
    is known.
    """

    number: int
    path: str
    where: str
    symbol: str
    kind: str
    url: str


@dataclass(frozen=True, slots=True)
class SourceList:
    """The sources of one answer, in the order of their numbers.

    *cited* is False for the closest sources of a question that the
    documents do not answer. *credits* holds the line of each credit that
    the sources ask for, once.
    """

    cited: bool
    lines: tuple[SourceLine, ...]
    credits: tuple[str, ...] = ()


def source_list(
    covered: bool,
    sources: Sequence[Chunk],
    link: Callable[[Chunk], str],
    kind_of: Callable[[Chunk], str] | None = None,
    files: Files | None = None,
    base: Path | None = None,
    credit_of: CreditOf | None = None,
) -> SourceList:
    """Return *sources*, numbered from 1, as the lines of a terminal name them.

    Take each value from the chunk, so no text of a file name or of a
    heading can change what a line shows. Write each path from *base*,
    or from the working directory when *base* is None.
    """
    lines = []
    for number, chunk in enumerate(sources, 1):
        place = chunk.location
        where = f":{place.start}" if isinstance(place, LineRange) else place.render()
        shown = display_path(chunk.path, base, files, openable=False)
        lines.append(
            SourceLine(
                number=number,
                path=plain_line(shown.as_posix()),
                where=plain_line(where),
                symbol=plain_line((chunk.symbol or "").rsplit(" > ", 1)[-1]),
                kind=plain_line(kind_of(chunk)) if kind_of else "",
                url=plain_line(link(chunk)),
            )
        )
    credits = credit_lines((chunk.path for chunk in sources), credit_of)
    return SourceList(covered, tuple(lines), tuple(credits))


def _cost(cost: float | None) -> str:
    """Return *cost* in dollars, or ``< $0.001`` when it rounds to zero."""
    if not cost:
        return ""
    return f"${cost:.3f}" if cost >= 0.0005 else "< $0.001"


def answer_footer(answer: "Answer") -> str:
    """Return one line of what an answer took: its time, model, reads, and cost.

    The line stands for the table of ``format_usage`` under a compact
    answer. Leave out a model or a cost that the answer does not name.
    """
    read = len(answer.sources)
    parts = [
        f"{answer.seconds:.1f} s",
        answer.model,
        f"read {read} chunk" if read == 1 else f"read {read} chunks",
        _cost(answer.cost_usd),
    ]
    return " · ".join(part for part in parts if part)


def _aligned(row: list[str], widths: list[int]) -> str:
    """Return *row* in columns: names to the left, numbers to the right."""
    right = (False, True, False, True, True)
    cells = [
        cell.rjust(width) if numeric else cell.ljust(width)
        for cell, width, numeric in zip(row, widths, right, strict=True)
        if width
    ]
    return "  ".join(cells).rstrip()


def _row(stage: str, usage: Mapping[str, object]) -> tuple[str, str, str]:
    """Return the model, tokens read, and tokens written of a stage."""
    if stage == "choosing" and usage.get("rerank_model"):
        return (
            str(usage["rerank_model"]),
            f"{_count(usage.get('rerank_input_tokens')):,}",
            f"{_count(usage.get('rerank_output_tokens')):,}",
        )
    if stage == "writing" and usage.get("model"):
        turns = _count(usage.get("turns"))
        many = f", {turns} turns" if turns > 1 else ""
        reads = _count(usage.get("reads"))
        many += f", {reads} rounds of reading" if reads else ""
        return (
            f"{usage['model']}{many}",
            f"{_count(usage.get('input_tokens')):,}",
            f"{_count(usage.get('output_tokens')):,}",
        )
    if stage == "checking" and usage.get("check_model"):
        failed = _count(usage.get("unconfirmed"))
        claims = _count(usage.get("claims_checked"))
        read = f", {claims} claims" if claims else ""
        out = f", {failed} unconfirmed" if failed else ""
        return (
            f"{usage['check_model']}{read}{out}",
            f"{_count(usage.get('check_input_tokens')):,}",
            f"{_count(usage.get('check_output_tokens')):,}",
        )
    if stage == "following":
        searches = usage.get("searches")
        count = len(searches) if isinstance(searches, list) else 0
        return (f"{count} searches" if count else "", "", "")
    return ("", "", "")


def _count(value: object) -> int:
    """Return *value* as a count, and 0 for anything that is not a number."""
    return int(value) if isinstance(value, (int, float)) else 0


def _seconds(value: object) -> float:
    """Return *value* as seconds, and 0 for anything that is not a number."""
    return float(value) if isinstance(value, (int, float)) else 0.0


def _unmarked(number: int) -> str:
    return ""


def layout_data(answer: "Answer") -> tuple[list[dict[str, object]], list[Chunk]]:
    """Return the layout of an answer as plain data, and the cited chunks.

    Number the citations in reading order, as ``format_answer`` prints
    them, so a client that shows the data and one that shows the text
    agree on what ``[n]`` means. An answer with no layout is one prose
    block. ``own`` marks the table that ish wrote of a whole tree, which
    cites nothing because it is no claim of a model.
    """
    from ish.application.answer import AnswerBlock

    numbers: dict[Chunk, int] = {}
    blocks = answer.blocks or (AnswerBlock(kind="prose", parts=answer.parts),)
    data: list[dict[str, object]] = []
    for block in blocks:
        entry: dict[str, object] = {"kind": block.kind, "heading": block.heading}
        if block.own:
            entry["own"] = True
        if block.kind in ("steps", "gaps"):
            entry["items"] = [
                f"{_claimed(p)}{_marks(p.cites, numbers)}" for p in block.parts
            ]
        else:
            entry["text"] = _joined(block.parts, numbers)
        if block.kind == "table":
            entry["columns"] = list(block.columns)
            entry["rows"] = [
                {
                    "cells": list(r.cells),
                    "cites": _marks(r.cites, numbers)
                    + (INFERENCE_ROW if _implied(r) else ""),
                }
                | ({"basis": r.basis} if r.basis else {})
                for r in block.rows
            ]
        data.append(entry)
    return data, list(numbers)


def _marks(
    cites: Sequence[Chunk],
    numbers: dict[Chunk, int],
    mark: Callable[[int], str] = bracket,
) -> str:
    return "".join(mark(numbers.setdefault(c, len(numbers) + 1)) for c in cites)


def _joined(
    parts: "Sequence[AnswerPart]",
    numbers: dict[Chunk, int],
    mark: Callable[[int], str] = bracket,
) -> str:
    """Join parts into text with their markers, as ``number_citations`` does."""
    return number_citations(_of_parts(parts), numbers, mark)[0]


def _render_terms(
    terms: "Sequence[AnswerTerm]",
    numbers: dict[Chunk, int],
    mark: Callable[[int], str],
) -> list[str]:
    """Render the acronyms of an answer as a list, each citing its source."""
    if not terms:
        return []
    lines = ["## Terms", ""]
    for term in terms:
        marks = _marks(term.cites, numbers, mark)
        lines.append(_fill(f"**{term.term}**: {term.meaning}{marks}", "- ", "  "))
    return [*lines, ""]


def terms_data(
    answer: "Answer", cited: list[Chunk]
) -> tuple[list[dict[str, object]], list[Chunk]]:
    """Return the acronyms of an answer as plain data, and the cited chunks.

    Number a source that only a term cites after the ones *cited* already
    holds, as ``format_answer`` does, so ``[n]`` means one source in the
    text, the data, and the Markdown.
    """
    numbers = {chunk: n for n, chunk in enumerate(cited, 1)}
    data: list[dict[str, object]] = [
        {
            "term": term.term,
            "meaning": term.meaning,
            "cites": [numbers.setdefault(c, len(numbers) + 1) for c in term.cites],
        }
        for term in answer.terms
    ]
    return data, list(numbers)


def _render(
    block: "AnswerBlock", numbers: dict[Chunk, int], mark: Callable[[int], str]
) -> list[str]:
    """Render one block as Markdown lines, numbering new citations in order."""
    lines = [f"### {block.heading}", ""] if block.heading else []
    if block.kind == "summary":
        return [
            _fill(_before("**Short answer:** ", _joined(block.parts, numbers, mark)))
        ]
    if block.kind == "gaps":
        lines = ["> **Not in the documents**", ">"]
        for part in block.parts:
            text = _item(part.text.strip(), _marks(part.cites, numbers, mark))
            lines += _fill(text, "> - ", ">   ").split("\n")
        return lines
    if block.kind == "steps":
        for n, part in enumerate(block.parts, 1):
            marker = f"{n}. "
            text = f"{marker}{_item(_claimed(part), _marks(part.cites, numbers, mark))}"
            lines.append(_fill(text, "", " " * len(marker)))
        return lines
    if block.kind == "table":
        if block.parts:
            lines += [_fill(_joined(block.parts, numbers, mark)), ""]
        return lines + _table(block, numbers, mark)
    for paragraph in _paragraphs(_joined(block.parts, numbers, mark)):
        lines += [_fill(paragraph), ""]
    return lines[:-1] if lines and lines[-1] == "" else lines


def _table(
    block: "AnswerBlock", numbers: dict[Chunk, int], mark: Callable[[int], str]
) -> list[str]:
    """Render a table with a column of citations, padded to line up in a terminal.

    The table that ish wrote cites nothing, so it has no such column.
    """
    width = max([len(block.columns)] + [len(r.cells) for r in block.rows])
    head = [*block.columns, *[""] * (width - len(block.columns)), "Sources"]
    body = [
        [
            *r.cells,
            *[""] * (width - len(r.cells)),
            _marks(r.cites, numbers, mark) + (INFERENCE_ROW if _implied(r) else ""),
        ]
        for r in block.rows
    ]
    cells = [[_cell(c) for c in row] for row in [head, *body]]
    if block.own:
        cells = [row[:-1] for row in cells]
    sizes = [max(len(row[i]) for row in cells) for i in range(len(cells[0]))]
    lines = []
    for n, row in enumerate(cells):
        lines.append(
            "| "
            + " | ".join(c.ljust(s) for c, s in zip(row, sizes, strict=True))
            + " |"
        )
        if n == 0:
            lines.append("|" + "|".join("-" * (s + 2) for s in sizes) + "|")
    return lines


def _of_parts(parts: "Sequence[AnswerPart]") -> "Answer":
    """Return an answer that holds *parts* alone, to number its citations."""
    from ish.application.answer import Answer

    return Answer(parts=tuple(parts), covered=True, sources=())


def _implied(held: "AnswerPart | AnswerRow") -> bool:
    """Return True when the sources of *held* imply it, and do not state it."""
    from ish.application.ports.language_model import IMPLIED

    return held.basis == IMPLIED


def _claimed(part: "AnswerPart") -> str:
    """Return the text of *part*, marked as an inference when its sources imply it."""
    text = part.text.strip()
    return _inferred(text) if _implied(part) else text


def _inferred(text: str) -> str:
    """Return *text* marked as an inference.

    A text that opens with a fence takes the mark on a line of its own,
    because a fence after other text opens no block.
    """
    return _before(INFERENCE, text.lstrip())


def quotes_by_chunk(answer: "Answer") -> dict[Chunk, list[str]]:
    """Return the words each cited chunk gave the answer, without repeats."""
    found: dict[Chunk, list[str]] = {}
    parts = [p for b in answer.blocks for p in b.parts] or list(answer.parts)
    rows = [r for b in answer.blocks for r in b.rows]
    for chunk, text in [q for p in parts for q in p.quotes] + [
        q for r in rows for q in r.quotes
    ]:
        kept = found.setdefault(chunk, [])
        if text not in kept:
            kept.append(text)
    return found


def _linked(place: str, url: str, title: str = "") -> str:
    """Return *place* as a Markdown link to *url*, or alone when it has no link.

    *title* is the title of the link, which a reader of Markdown shows on hover.
    """
    if not url:
        return place
    return f'[{place}]({url} "{title}")' if title else f"[{place}]({url})"


def _cell(text: str) -> str:
    return _one_line(text).replace("|", "\\|")


def _paragraphs(text: str) -> list[str]:
    """Return the paragraphs of *text*: each piece between two newlines in a row.

    Two newlines in a row inside a fenced block end no paragraph, so a
    block of code with a blank line stays one piece. A piece of
    whitespace alone is no paragraph.
    """
    found = fences(text)
    pieces: list[str] = []
    start = 0
    for gap in re.finditer("\n\n", text):
        if not in_fence(gap.start(), found):
            pieces.append(text[start : gap.start()])
            start = gap.end()
    pieces.append(text[start:])
    return [piece for piece in pieces if piece.strip()]


def _fill(text: str, indent: str = "", hanging: str | None = None) -> str:
    """Wrap the prose of *text* to ``WIDTH``, never inside a word.

    Start the first line with *indent*, and every later line with
    *hanging*, which is *indent* unless given. Keep each line of a
    fenced block as it is, after the same indent, because a line of code
    means what its spaces and breaks say. Start the prose after a block
    on a line of its own.
    """
    hanging = indent if hanging is None else hanging
    lines: list[str] = []
    start = 0
    spans = [(fence.start, fence.end) for fence in fences(text)]
    for opened, closed in [*spans, (len(text), len(text))]:
        prose = text[start:opened]
        if prose.strip():
            lines.append(_wrapped(prose, hanging if lines else indent, hanging))
        for line in text[opened:closed].split("\n") if closed > opened else ():
            lead = hanging if lines else indent
            # A blank line of code takes no spaces at its end.
            lines.append(f"{lead}{line}" if line else lead.rstrip())
        start = closed
    return "\n".join(lines)


def _wrapped(text: str, indent: str, hanging: str) -> str:
    """Wrap *text* as one paragraph to ``WIDTH``, never inside a word."""
    import textwrap

    return textwrap.fill(
        _one_line(text),
        width=WIDTH,
        initial_indent=indent,
        subsequent_indent=hanging,
        break_long_words=False,
        break_on_hyphens=False,
    )


def _one_line(text: str) -> str:
    return " ".join(text.split())


def listing_lines(entries: Sequence[Mapping[str, object]]) -> list[str]:
    """Return each source, label, or type of a listing as one line of columns.

    Write the name, then the count of chunks. A source adds where it is,
    its labels, and its credit. Pad each column to its widest cell.
    """
    rows = [
        [
            plain_line(cell)
            for cell in (
                str(entry["name"]),
                str(entry["chunks"]),
                *_source_cells(entry),
            )
        ]
        for entry in entries
    ]
    # Every row of one listing has the same columns.
    widths = [max(len(cell) for cell in column) for column in zip(*rows, strict=True)]
    return [
        "  ".join(
            cell.ljust(width) for cell, width in zip(row, widths, strict=True)
        ).rstrip()
        for row in rows
    ]


def _source_cells(entry: Mapping[str, object]) -> list[str]:
    """Return where a source is, its labels, and its credit, or nothing.

    A label and a type have none of the three.
    """
    if "server" not in entry:
        return []
    where = f"{entry['server']} {entry.get('where', '')}".rstrip()
    if entry.get("revision"):
        where += f"@{entry['revision']}"
    labels = entry.get("labels")
    credit = entry.get("credit")
    return [
        where,
        ",".join(map(str, labels)) if isinstance(labels, list) else "",
        f"{CREDIT}{credit}" if credit else "",
    ]
