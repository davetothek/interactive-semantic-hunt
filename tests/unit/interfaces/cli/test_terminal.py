"""Test what a terminal shows of an answer: rendered on request, and the grey."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

from ish.application.answer import Answer, AnswerBlock, AnswerPart, AnswerRow
from ish.domain.chunk import Chunk
from ish.interfaces import format as fmt
from ish.interfaces import terminal_replies
from ish.interfaces.cli import terminal as term
from ish.interfaces.cli.terminal import GREY, THEMES, grey, rendered
from ish.interfaces.format import SourceLine, SourceList, format_answer

SOURCE = Chunk(
    path=Path("/docs/spec/a.adoc"),
    text="x",
    kind="section",
    language="asciidoc",
    symbol="Overview > Exposure",
    start_line=12,
    end_line=27,
)
URL = "https://docs.example.com/spec/a.adoc#L12-27"
ESCAPE = "\033"


def _markdown(answer: Answer) -> str:
    return format_answer(answer, "how is it split", lambda chunk: URL)


def _covered() -> str:
    part = AnswerPart("It uses `AEMODE` and **two** modes.", (SOURCE,))
    blocks = (
        AnswerBlock("summary", parts=(part,)),
        AnswerBlock(
            "table",
            heading="Registers",
            columns=("Register", "Reset"),
            rows=(AnswerRow(("AEMODE", "0x2"), (SOURCE,)),),
        ),
        AnswerBlock("steps", parts=(AnswerPart("Write the mode.", (SOURCE,)),)),
        AnswerBlock("gaps", parts=(AnswerPart("No source names the boundary."),)),
    )
    return _markdown(
        Answer(parts=(part,), covered=True, sources=(SOURCE,), blocks=blocks)
    )


def _not_covered() -> str:
    return _markdown(Answer(parts=(), covered=False, sources=(SOURCE,)))


@pytest.fixture(autouse=True)
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Name a terminal that takes color, whatever runs the suite."""
    monkeypatch.setenv("TERM", "xterm-256color")


class TestASourceNameWithBracketsInTheFullList:
    """A source whose file name holds ``]`` stays a linked item of the list."""

    MARKDOWN = (
        "Text [^1].\n\n## Sources\n\n"
        "[^1]: [f[1].md:3](file:///d/f%5B1%5D.md)\n    docs/\n"
        "[^2]: [b.md:3](file:///d/b.md)\n    docs/\n"
    )

    def test_each_source_keeps_its_own_line_and_link(self) -> None:
        out = rendered(self.MARKDOWN, width=80, color=True, grey_sources=True)
        lines = [line for line in out.split("\n") if "docs/" not in line]
        assert "file:///d/f%5B1%5D.md" in lines[-2]
        assert "f[1].md:3" in lines[-2]
        assert "b.md:3" in lines[-1]

    def test_the_url_of_each_number_is_found(self) -> None:
        assert term._urls(self.MARKDOWN.split("\n")) == {
            "1": "file:///d/f%5B1%5D.md",
            "2": "file:///d/b.md",
        }


class TestBlankLinesOfCodeInTheCompactForm:
    """Two blank lines of code stay two, and blocks keep one blank line apart."""

    MARKDOWN = "# Q\n\nIntro.\n\n```py\na = 1\n\n\nb = 2\n```\n\nAfter.\n"

    @pytest.mark.parametrize("color", [False, True])
    def test_both_blank_lines_of_code_show(self, color: bool) -> None:
        out = term.compact(self.MARKDOWN, width=80, color=color)
        plain = re.sub(r"\x1b\[[0-9;]*m", "", out).split("\n")
        at = plain.index(" a = 1")
        assert plain[at : at + 4] == [" a = 1", "", "", " b = 2"]
        assert "\ue000" not in out

    def test_a_quoted_block_with_a_citation_is_code(self) -> None:
        text = "# Q\n\n> ~~~\n> see [2]\n> ~~~\n"
        out = term.compact(text, width=80, color=True, links={2: "file:///x"})
        assert "file:///x" not in out

    def test_the_text_around_a_block_keeps_one_blank_line(self) -> None:
        out = term.compact(self.MARKDOWN, width=80, color=False).split("\n")
        assert out == [
            "❯ Q",
            "",
            "Intro.",
            "",
            " a = 1",
            "",
            "",
            " b = 2",
            "",
            "After.",
            "",
        ]


class TestRenderedWithoutColor:
    """The layout alone, with no escape code."""

    def test_it_holds_no_escape_code(self) -> None:
        assert ESCAPE not in rendered(_covered(), width=80, color=False)

    def test_the_markup_is_gone(self) -> None:
        out = rendered(_covered(), width=80, color=False)
        for mark in ("# ", "**", "`", "|", "[^", "> "):
            assert mark not in out
        assert "Short answer: It uses AEMODE and two modes. [1]" in out

    def test_a_table_row_stays_on_one_line(self) -> None:
        out = rendered(_covered(), width=80, color=False)
        assert any(line.split() == ["AEMODE", "0x2", "[1]"] for line in out.split("\n"))

    def test_a_source_is_a_numbered_item_with_a_line_for_each_detail(self) -> None:
        lines = rendered(_covered(), width=80, color=False).split("\n")
        at = lines.index(f" 1 a.adoc:12-27 ({URL})")
        assert lines[at + 1 : at + 3] == ["   Overview › Exposure", "   /docs/spec/"]

    def test_a_closest_source_keeps_its_details_apart(self) -> None:
        lines = rendered(_not_covered(), width=80, color=False).split("\n")
        at = lines.index(f" 1 a.adoc:12-27 ({URL})")
        assert lines[at + 1 : at + 3] == ["   Overview › Exposure", "   /docs/spec/"]

    def test_no_line_passes_the_width_or_ends_in_a_space(self) -> None:
        text = "A sentence of prose that runs on. " * 8
        lines = rendered(text, width=40, color=False).split("\n")
        assert len(lines) > 1
        assert all(len(line) <= 40 and line == line.rstrip() for line in lines)

    def test_a_link_to_a_file_prints_its_url(self) -> None:
        out = rendered("[a.md:1-2](file:///x/a.md#L1-2)", width=80, color=False)
        assert out == "a.md:1-2 (file:///x/a.md#L1-2)"

    def test_a_code_span_that_reads_as_a_marker_stays(self) -> None:
        assert "[^1]" in rendered("Match `[^1]` here.", width=80, color=False)


class TestRenderedWithColor:
    def test_it_styles_the_text(self) -> None:
        assert f"{ESCAPE}[" in rendered(_covered(), width=80, color=True)

    def test_a_source_opens_with_a_click_and_hides_its_url(self) -> None:
        out = rendered(_covered(), width=80, color=True)
        assert f";{URL}{ESCAPE}\\" in out
        assert f"({URL})" not in out

    def test_a_marker_opens_its_source(self) -> None:
        out = rendered(
            f"It does. [^1]\n\n[^1]: [a.adoc:1-2]({URL})", width=80, color=True
        )
        marker = out.split("\n")[0]
        assert f";{URL}{ESCAPE}\\" in marker and "[1]" in marker

    def test_a_link_to_a_file_opens_the_file(self) -> None:
        out = rendered("[a.md:1-2](file:///x/a.md#L1-2)", width=80, color=True)
        assert f";file:///x/a.md#L1-2{ESCAPE}\\" in out and "ish-file" not in out

    def test_a_marker_with_no_source_is_a_plain_number(self) -> None:
        out = rendered("It does. [^7]", width=80, color=True)
        assert "[7]" in out and f"{ESCAPE}]8" not in out


class TestPlainMarkers:
    """A chat marks a citation as ``[n]``, and lists its sources by number."""

    REPLY = f"It does. [1] [2]\n\n1. [a.adoc:1-2]({URL})\n2. [b.adoc:3-4]({URL}b)"

    def test_each_marker_opens_its_source(self) -> None:
        marker = rendered(self.REPLY, width=80, color=True).split("\n")[0]
        assert f";{URL}{ESCAPE}\\" in marker and f";{URL}b{ESCAPE}\\" in marker

    def test_a_footnote_on_a_word_is_no_marker(self) -> None:
        """A register such as x[^2] read as a citation of the answer."""
        text = f"Reg x[^2] set. [1]\n\n1. [a.adoc:1-2]({URL})"
        out = rendered(text, width=80, color=False)
        assert "x[^2]" in out.split("\n")[0]

    def test_brackets_on_a_word_or_before_a_link_are_no_marker(self) -> None:
        text = f"Read reg[1] or [1](https://e.invalid/x).\n\n1. [a.adoc:1-2]({URL})"
        first = rendered(text, width=80, color=True).split("\n")[0]
        assert URL not in first


class TestGreySources:
    """A chat shows its sources in grey, so the answer stands out."""

    def _lines(self, color: bool = True) -> list[str]:
        out = rendered(_covered(), width=80, color=color, grey_sources=True)
        return out.split("\n")

    def test_only_the_sources_are_grey(self) -> None:
        lines = self._lines()
        first = next(n for n, line in enumerate(lines) if "a.adoc:12-27" in line)
        assert all(GREY in line for line in lines[first : first + 3])
        assert not any(GREY in line for line in lines[:first])

    def test_a_line_ends_with_no_padding(self) -> None:
        assert not any(
            line.endswith(f" {ESCAPE}[0m") or line.endswith(" ")
            for line in self._lines()
        )

    def test_the_layout_is_that_of_one_rendering(self) -> None:
        def shown(text: str) -> str:
            return re.sub(r"\033\[[0-9;]*m|\033\]8;[^\033]*\033\\", "", text)

        whole = rendered(_covered(), width=80, color=True)
        assert shown("\n".join(self._lines())) == shown(whole)

    def test_with_no_color_it_is_the_plain_rendering(self) -> None:
        plain = rendered(_covered(), width=80, color=False)
        assert "\n".join(self._lines(color=False)) == plain


class TestThemes:
    """The settings name the theme of a rendered answer."""

    TEXT = "## Watchdog\n\nIt uses `AEMODE`.\n\n```c\nwdt_kick();\n```"

    def test_the_default_is_quiet(self) -> None:
        assert rendered(self.TEXT, width=80, color=True) == rendered(
            self.TEXT, width=80, color=True, theme="quiet"
        )

    def test_quiet_draws_a_heading_in_bold_with_no_color(self) -> None:
        heading = rendered(self.TEXT, width=80, color=True).split("\n")[0]
        assert f"{ESCAPE}[1m" in heading and ";35m" not in heading

    def test_rich_draws_a_heading_in_the_colors_of_rich(self) -> None:
        heading = rendered(self.TEXT, width=80, color=True, theme="rich")
        assert f"{ESCAPE}[4;35m" in heading.split("\n")[0]

    @pytest.mark.parametrize("name", sorted(THEMES))
    def test_each_theme_keeps_the_layout(self, name: str) -> None:
        def shown(text: str) -> str:
            return re.sub(r"\033\[[0-9;]*m|\033\]8;[^\033]*\033\\", "", text)

        out = rendered(_covered(), width=80, color=True, theme=name)
        assert shown(out) == shown(rendered(_covered(), width=80, color=True))

    def test_glow_paints_a_code_block_on_a_dark_ground(self) -> None:
        glow = rendered(self.TEXT, width=80, color=True, theme="glow")
        quiet = rendered(self.TEXT, width=80, color=True)
        assert ";48;" in glow and ";48;" not in quiet

    def test_an_unknown_name_is_reported_once_and_draws_the_default(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        out = [
            rendered(self.TEXT, width=80, color=True, theme="no-such-theme")
            for _ in range(2)
        ]
        assert out == [rendered(self.TEXT, width=80, color=True)] * 2
        warnings = [r.getMessage() for r in caplog.records]
        assert warnings == [
            "There is no render theme named no-such-theme. "
            "Use one of: quiet, accent, glow, rich"
        ]


class TestGrey:
    def test_grey_wraps_a_line(self) -> None:
        assert grey("x").startswith(GREY) and grey("x").endswith("\033[0m")


class TestRichLoadsOnlyToRender:
    """A search and a plain answer never pay for the import of Rich."""

    def test_the_cli_imports_no_rich(self) -> None:
        code = (
            "import sys; "
            "import ish.interfaces.cli.main, ish.interfaces.cli.terminal; "
            "bad = [m for m in sys.modules if m.split('.')[0] == 'rich']; "
            "assert not bad, bad"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr

    def test_a_query_imports_no_rich(self, tmp_path) -> None:
        """format.py counts cells with Rich, inside the function that counts."""
        (tmp_path / "boot.py").write_text("def watchdog():\n    pass\n")
        code = (
            "import sys\n"
            "from ish import bootstrap\n"
            "from ish.interfaces.cli.main import main\n"
            "class Fake:\n"
            "    model_name = 'fake'\n"
            "    def embed_documents(self, texts):\n"
            "        return [[1.0, 1.0] for _ in texts]\n"
            "    def embed_query(self, text):\n"
            "        return [1.0, 1.0]\n"
            "bootstrap.build_embedder = lambda settings: Fake()\n"
            f"code = main(['watchdog', {str(tmp_path)!r}, '--no-cache', "
            "'--no-git'])\n"
            "bad = [m for m in sys.modules if m.split('.')[0] == 'rich']\n"
            "assert code == 0 and not bad, (code, bad)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr
        assert "boot.py" in result.stdout


class TestTheThemeOfAPicker:
    """The picker drew the dark theme of Textual on every terminal."""

    @pytest.mark.parametrize(
        ("reply", "theme"),
        [
            ("\x1b]11;rgb:ffff/ffff/ffff\x1b\\", "ish-paper"),
            ("\x1b]11;rgb:fdfd/f6f6/e3e3\x07", "ish-paper"),
            ("\x1b]11;rgb:1d1d/2020/2121\x1b\\", "ish-ink"),
            ("\x1b]11;rgb:f/f/f\x07", "ish-paper"),
        ],
    )
    def test_the_background_the_terminal_names_chooses(
        self, reply: str, theme: str
    ) -> None:
        environ = {"TERM": "xterm-256color"}
        assert term.tui_theme("", environ=environ, ask=lambda: reply) == theme

    def test_each_theme_of_the_start_is_registered(self) -> None:
        from textual.theme import BUILTIN_THEMES

        from ish.interfaces.tui.theme import THEMES as OWN

        dark = {theme.name: theme.dark for theme in OWN}
        assert dark == {term.OWN_LIGHT_THEME: False, term.OWN_DARK_THEME: True}
        assert {term.LIGHT_THEME, term.DARK_THEME} <= set(BUILTIN_THEMES)

    @pytest.mark.parametrize(
        ("environ", "own"),
        [
            ({"TERM": "xterm", "COLORTERM": "truecolor"}, True),
            ({"TERM": "tmux-256color"}, True),
            ({"TERM": "xterm-kitty"}, True),
            ({"TERM": "xterm"}, False),
            ({"TERM": "xterm-16color"}, False),
            ({"TERM": "linux"}, False),
            ({"TERM": "dumb"}, False),
            ({}, False),
            ({"TERM": "xterm-256color", "NO_COLOR": "1"}, False),
            ({"TERM": "xterm-256color", "NO_COLOR": ""}, False),
            ({"TERM": "xterm-256color", "TEXTUAL_COLOR_SYSTEM": "standard"}, False),
            ({"TERM": "xterm", "TEXTUAL_COLOR_SYSTEM": "truecolor"}, True),
        ],
    )
    def test_few_colors_keep_the_colors_of_the_terminal(
        self, environ: dict[str, str], own: bool
    ) -> None:
        """In 16 colors, the tint of the selected row is the background."""

        def started(reply: str) -> str:
            return term.tui_theme("", environ=environ, ask=lambda: reply)

        light = started("\x1b]11;rgb:ffff/ffff/ffff\x1b\\")
        dark = started("\x1b]11;rgb:0000/0000/0000\x1b\\")
        assert light == ("ish-paper" if own else "ansi-light")
        assert dark == ("ish-ink" if own else "ansi-dark")

    @pytest.mark.parametrize(
        ("colorfgbg", "theme"),
        [("0;15", "ansi-light"), ("15;0", "ansi-dark"), ("", "ansi-dark")],
    )
    @pytest.mark.parametrize("reply", [None, "garbage"])
    def test_no_answer_keeps_the_colors_of_a_terminal_with_every_color(
        self, reply: str | None, colorfgbg: str, theme: str
    ) -> None:
        """COLORFGBG is no answer: a shell can hold the one of another terminal."""
        environ = {
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "COLORFGBG": colorfgbg,
        }
        assert term.tui_theme("", environ=environ, ask=lambda: reply) == theme

    def test_a_theme_the_settings_name_wins(self) -> None:
        def never() -> str:
            raise AssertionError("asked the terminal")

        assert term.tui_theme("gruvbox", ask=never) == "gruvbox"

    @pytest.mark.parametrize(
        ("colorfgbg", "theme"),
        [
            ("0;15", "ansi-light"),
            ("0;default;7", "ansi-light"),
            ("15;0", "ansi-dark"),
            ("", "ansi-dark"),
        ],
    )
    def test_a_terminal_that_does_not_answer_is_read_from_colorfgbg(
        self, colorfgbg: str, theme: str
    ) -> None:
        environ = {"COLORFGBG": colorfgbg}
        assert term.tui_theme("", environ=environ, ask=lambda: None) == theme

    def test_with_neither_the_theme_is_dark(self) -> None:
        assert term.tui_theme("", environ={}, ask=lambda: "garbage") == "ansi-dark"
        assert term.is_light(environ={}, ask=lambda: None) is False


class TestAskTheTerminal:
    """A real terminal, made of a pseudo-terminal that answers as one does."""

    @staticmethod
    def answering(reply: bytes | None):
        import os
        import pty
        import threading

        main, side = pty.openpty()
        name = os.ttyname(side)

        def answer() -> None:
            asked = os.read(main, 64)
            if reply is not None and asked == b"\x1b]11;?\x1b\\":
                os.write(main, reply)

        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        return name, (main, side), thread

    def test_the_reply_of_the_terminal_is_read(self) -> None:
        import os

        name, fds, thread = self.answering(b"\x1b]11;rgb:ffff/ffff/ffff\x1b\\")
        try:
            assert term.background_reply(name, seconds=2) == (
                "\x1b]11;rgb:ffff/ffff/ffff\x1b\\"
            )
            thread.join(timeout=2)
        finally:
            for fd in fds:
                os.close(fd)

    def test_a_terminal_that_says_nothing_gives_nothing(self) -> None:
        import os

        name, fds, thread = self.answering(None)
        try:
            assert term.background_reply(name, seconds=0.05) is None
        finally:
            for fd in fds:
                os.close(fd)

    @pytest.mark.parametrize(
        ("before", "answers", "typed"),
        [
            # Keys before the question, before the reply, and after it.
            (b"wat", [b"ch\x1b]11;rgb:ffff/ffff/ffff\x1b\\", b""], "watch"),
            (b"", [b"\x1b]11;rgb:ffff/ffff/ffff\x1b\\!"], "!"),
            # A reply in pieces, with a key between the question and the reply.
            (b"", [b"a", b"\x1b]11;rgb:ffff/", b"ffff/ffff\x1b", b"\\"], "a"),
            # This mode reads the Enter key as a line feed.
            (b"why\r", [b"\x1b]11;rgb:ffff/ffff/ffff\x1b\\"], "why\r"),
            ("\u00e6".encode(), [b"\x1b]11;rgb:ffff/ffff/ffff\x1b\\"], "\u00e6"),
        ],
    )
    def test_the_keys_of_the_person_are_kept(
        self, monkeypatch, before: bytes, answers: list[bytes], typed: str
    ) -> None:
        import os
        import pty
        import select

        main, side = pty.openpty()
        asks = select.select
        pieces = list(answers)

        def answering(*given):
            """Answer with the next piece once nothing else waits."""
            if pieces and not asks([side], [], [], 0)[0]:
                os.write(main, pieces.pop(0))
            return asks(*given)

        monkeypatch.setattr(select, "select", answering)
        try:
            os.write(main, before)
            assert term.background_reply(os.ttyname(side), seconds=5) == (
                "\x1b]11;rgb:ffff/ffff/ffff\x1b\\"
            )
            assert terminal_replies.take_typed() == typed
        finally:
            os.close(main)
            os.close(side)

    def test_the_keys_are_kept_when_no_reply_comes(self) -> None:
        import os
        import pty

        main, side = pty.openpty()
        try:
            os.write(main, b"watch")
            assert term.background_reply(os.ttyname(side), seconds=0.05) is None
            assert terminal_replies.take_typed() == "watch"
            assert terminal_replies.take_typed() == ""
        finally:
            os.close(main)
            os.close(side)

    def test_a_file_that_is_no_terminal_gives_nothing(self, tmp_path) -> None:
        plain = tmp_path / "plain"
        plain.write_text("")
        assert term.background_reply(str(plain)) is None
        assert term.background_reply(str(tmp_path / "gone")) is None

    def test_a_system_with_no_termios_gives_nothing(self, monkeypatch) -> None:
        import sys

        monkeypatch.setitem(sys.modules, "termios", None)
        assert term.background_reply() is None


def _plain(text: str) -> str:
    """Return *text* with no escape code of a style or a link."""
    return re.sub(r"\033\[[0-9;]*m|\033\]8;[^\033]*\033\\", "", text)


def _source(number: int, path: str, where: str, symbol: str, kind: str) -> SourceLine:
    """Return one source of a list, with a link to its file."""
    return SourceLine(number, path, where, symbol, kind, f"file:///r/{path}#L{where}")


# Five sources of three files, as an answer of `ish ask` cites them.
SOURCES = SourceList(
    True,
    (
        _source(1, "docs/how.md", ":3", "The gate", "doc"),
        _source(2, "src/rank.py", ":1", "rank", "code"),
        _source(
            3, "tests/test_rank.py", ":1", "test_no_lexical_hit_keeps_order", "test"
        ),
        _source(
            4, "tests/test_rank.py", ":5", "test_prose_asks_the_vector_half", "test"
        ),
        _source(5, "docs/how.md", ":7", "Fusion", "doc"),
    ),
)

ROOT = Path("/r")


def _chunk(path: str, symbol: str | None, start: int = 1) -> Chunk:
    """Return a chunk of the file *path* under ``/r``."""
    return Chunk(ROOT / path, "x", "section", "markdown", symbol, start, start + 4)


def _kind(chunk: Chunk) -> str:
    return "test" if "/tests/" in str(chunk.path) else "doc"


def _drawn(answer: Answer, width: int = 80, color: bool = False, **named) -> str:
    """Return *answer* as a terminal shows it, one line for each file of sources."""
    kind_of = named.get("kind_of", _kind)
    markdown, cited = fmt.answer_text(
        answer, "q", lambda c: c.path.as_uri(), kind_of=kind_of, sources=False
    )
    listed = fmt.source_list(answer.covered, cited, lambda c: c.path.as_uri(), kind_of)
    return term.compact(markdown, width=width, color=color, sources=listed)


def _cited(*chunks: Chunk) -> Answer:
    """Return an answer of one part that cites *chunks*."""
    return Answer(
        parts=(AnswerPart("Text", chunks),), covered=True, sources=tuple(chunks)
    )


class TestCompact:
    """An answer of `ish ask` on a terminal, in 80 columns."""

    def test_it_keeps_to_80_columns_on_a_wider_terminal(self) -> None:
        lines = term.compact(_covered(), width=200, color=False).split("\n")
        assert max(len(line) for line in lines) == 80

    def test_it_keeps_to_a_narrower_terminal(self) -> None:
        lines = term.compact(_covered(), width=60, color=False).split("\n")
        assert "Registers " + "─" * 50 in lines
        assert max(len(line) for line in lines) == 60

    def test_the_question_is_one_line_after_the_prompt(self) -> None:
        lines = term.compact(_covered(), width=80, color=False).split("\n")
        assert lines[:2] == ["❯ how is it split", ""]

    def test_a_long_question_wraps_under_itself(self) -> None:
        question = " ".join(["word"] * 30)
        lines = term.compact(f"# {question}\n", width=40, color=False).split("\n")
        assert lines[0].startswith("❯ word") and lines[1].startswith("  word")
        assert all(len(line) <= 40 for line in lines)

    def test_a_streamed_question_keeps_one_blank_line_below_it(self) -> None:
        assert term.compact("# q\n", width=80, color=False) == "❯ q\n"

    def test_a_piece_starts_with_no_blank_line(self) -> None:
        # The piece before it ends with one.
        assert term.compact("\n\nIt resets.\n", width=80, color=False) == (
            "It resets.\n"
        )

    def test_a_heading_has_a_thin_rule_and_its_text_right_below(self) -> None:
        lines = term.compact(_covered(), width=80, color=False).split("\n")
        at = lines.index("Registers " + "─" * 70)
        assert lines[at + 1].strip()

    def test_a_heading_too_long_for_a_rule_stands_alone(self) -> None:
        heading = "x" * 79
        assert term.compact(f"### {heading}", width=80, color=False) == heading

    def test_a_heading_at_the_end_of_a_piece_is_drawn(self) -> None:
        assert term.compact("### End", width=20, color=False) == "End " + "─" * 16

    def test_the_question_takes_the_accent_of_the_theme(self) -> None:
        quiet = term.compact("# q\n", width=80, color=True)
        glow = term.compact("# q\n", width=80, color=True, theme="glow")
        assert "\033[1;34m❯ q" in quiet
        assert "\033[1;34m" not in glow and "❯ q" in glow

    def test_without_color_it_holds_no_escape_code(self) -> None:
        out = term.compact(_covered(), width=80, color=False)
        assert ESCAPE not in out and "[1]" in out


class TestCompactCitations:
    def test_a_citation_opens_the_url_its_number_links(self) -> None:
        out = term.compact("It resets. [^1]", width=80, color=True, links={1: URL})
        assert "\033]8;id=" in out and f";{URL}\033\\" in out
        assert _plain(out) == "It resets. [1]"

    def test_a_citation_opens_a_source_the_piece_lists(self) -> None:
        out = term.compact(_covered(), width=80, color=True)
        summary = next(line for line in out.split("\n") if "Short answer" in line)
        assert f";{URL}\033\\" in summary

    def test_a_citation_opens_the_url_of_its_source(self) -> None:
        out = term.compact("It works. [^2]", width=80, color=True, sources=SOURCES)
        assert ";file:///r/src/rank.py#L:1\033\\" in out.split("\n")[0]

    def test_without_color_a_citation_is_its_number(self) -> None:
        out = term.compact("It resets. [^1]", width=80, color=False, links={1: URL})
        assert out == "It resets. [1]"


class TestALineOfCodeListsNoSource:
    """A line of code that looks like a source gave its URL to a citation."""

    def test_the_urls_skip_a_fenced_block(self) -> None:
        lines = [
            "[^1]: [boot.md:1](file:///r/boot.md)",
            "```md",
            "[^1]: [other.md:1](https://docs.example.com/x)",
            "```",
        ]
        assert term._urls(lines) == {"1": "file:///r/boot.md"}


class TestCompactSources:
    def test_one_line_for_each_file_under_a_heading_that_counts_them(self) -> None:
        lines = term.compact("", width=80, color=False, sources=SOURCES).split("\n")
        heading = "Sources · 5 cited from 3 files: 2 doc, 1 code, 2 test"
        assert lines[0] == f"{heading} " + "─" * (79 - len(heading))
        # The numbers take one column, so the files line up.
        assert [line[:6] for line in lines[1:]] == ["[1,5] ", "[2]   ", "[3-4] "]
        assert [line.split()[:2] for line in lines[1:]] == [
            ["[1,5]", "docs/how.md:3"],
            ["[2]", "src/rank.py:1"],
            ["[3-4]", "tests/test_rank.py:1"],
        ]
        assert lines[1].split()[2:] == ["The", "gate", "·", "Fusion", "doc"]
        assert all(len(line) == 80 for line in lines)

    def test_the_sources_follow_the_text_after_a_blank_line(self) -> None:
        out = term.compact("It resets. [^1]\n", width=80, color=False, sources=SOURCES)
        assert out.split("\n")[:3] == ["It resets. [1]", "", out.split("\n")[2]]
        assert out.split("\n")[2].startswith("Sources · 5 cited")

    def test_symbols_that_do_not_fit_are_counted(self) -> None:
        lines = term.compact("", width=72, color=False, sources=SOURCES).split("\n")
        assert lines[3].split()[2:] == ["2", "tests", "test"]

    def test_one_symbol_that_does_not_fit_is_left_out(self) -> None:
        one = SourceList(True, SOURCES.lines[2:3])
        row = term.compact("", width=50, color=False, sources=one).split("\n")[1]
        assert row.split() == ["[3]", "tests/test_rank.py:1", "test"]
        assert "…" not in row

    def test_a_narrow_row_counts_or_leaves_out_its_symbols(self) -> None:
        lines = term.compact("", width=40, color=False, sources=SOURCES).split("\n")
        assert lines[-1].split() == ["[3-4]", "tests/test_rank.py:1", "test"]
        assert all(len(line) <= 40 for line in lines)

    def test_a_long_path_is_cut_in_its_middle(self) -> None:
        path = "very/" + "long_directory_name/" * 4 + "file_with_a_long_name.py"
        one = SourceList(True, (_source(1, path, ":12", "run", "code"),))
        row = term.compact("", width=60, color=False, sources=one).split("\n")[1]
        assert row.startswith("[1] very/long_directory_")
        assert "…/file_with_a_long_name.py:12" in row and row.endswith("code")
        assert len(row) == 60

    def test_a_file_name_too_long_for_its_type_leaves_out_the_type(self) -> None:
        name = "a_file_name_that_takes_the_whole_line.py"
        one = SourceList(True, (_source(1, f"src/{name}", ":3", "run", "code"),))
        row = term.compact("", width=44, color=False, sources=one).split("\n")[1]
        assert row == "[1] …" + f"{name}:3"[-39:]

    def test_a_file_name_wider_than_the_line_keeps_its_end(self) -> None:
        name = "x" * 60 + ".py"
        one = SourceList(True, (_source(1, name, ":3", "run", ""),))
        row = term.compact("", width=40, color=False, sources=one).split("\n")[1]
        assert row == "[1] …" + "x" * 30 + ".py:3"

    def test_the_place_links_to_the_first_source_of_its_file(self) -> None:
        out = term.compact("", width=80, color=True, sources=SOURCES)
        row = next(line for line in out.split("\n") if "how.md" in line)
        assert ";file:///r/docs/how.md#L:3\033\\" in row
        assert "#L:7" not in row

    def test_the_closest_sources_are_counted_as_found_not_cited(self) -> None:
        closest = SourceList(False, SOURCES.lines[:1])
        out = term.compact("", width=80, color=False, sources=closest)
        assert out.startswith("Closest sources · 1 from 1 file: 1 doc ─")

    def test_a_source_with_no_link_has_none(self) -> None:
        one = SourceList(True, (SourceLine(1, "a.md", ":1", "A", "doc", ""),))
        row = term.compact("", width=40, color=True, sources=one).split("\n")[1]
        assert _plain(row) == "[1] a.md:1  A" + " " * 24 + "doc"
        assert "\033]8;" not in row

    def test_a_page_is_a_place(self) -> None:
        one = SourceList(True, (SourceLine(1, "spec.pdf", "#page=3", "", "doc", ""),))
        row = term.compact("", width=80, color=False, sources=one).split("\n")[1]
        assert row.split() == ["[1]", "spec.pdf#page=3", "doc"]

    def test_no_sources_draw_no_heading(self) -> None:
        empty = SourceList(True, ())
        assert term.compact("Text.", width=80, color=False, sources=empty) == "Text."

    def test_full_lists_each_source_as_rendered_does(self) -> None:
        lines = term.compact(_covered(), width=80, color=False).split("\n")
        at = next(n for n, line in enumerate(lines) if line.startswith("Sources"))
        assert lines[at] == "Sources " + "─" * 72
        assert lines[at + 1 : at + 4] == [
            f" 1 a.adoc:12-27 ({URL})",
            "   Overview › Exposure",
            "   /docs/spec/",
        ]


class TestASectionNamedSourcesKeepsItsText:
    """A model may head a section "Sources". The list of sources is apart."""

    def test_the_section_and_its_prose_show(self) -> None:
        source = _chunk("docs/pll.md", "PLL")
        blocks = (
            AnswerBlock("summary", parts=(AnswerPart("Two inputs.", (source,)),)),
            AnswerBlock(
                "prose",
                heading="Sources",
                parts=(AnswerPart("The PLL takes the crystal.", (source,)),),
            ),
        )
        answer = Answer(
            parts=tuple(p for b in blocks for p in b.parts),
            covered=True,
            sources=(source,),
            blocks=blocks,
        )
        lines = _drawn(answer).split("\n")
        at = lines.index("Sources " + "─" * 72)
        assert lines[at + 1] == "The PLL takes the crystal. [1]"
        assert lines[-1].startswith("[1] /r/docs/pll.md:1  PLL")


class TestAHashInAFileName:
    """Two files whose names differ after a ``#`` stay two files."""

    def test_each_file_keeps_its_line_and_its_link(self) -> None:
        one, two = _chunk("docs/e#1.md", "One"), _chunk("docs/e#2.md", "Two", 7)
        out = _drawn(_cited(one, two), color=True)
        rows = [_plain(line) for line in out.split("\n")[-2:]]
        assert [row.split()[:2] for row in rows] == [
            ["[1]", "/r/docs/e#1.md:1"],
            ["[2]", "/r/docs/e#2.md:7"],
        ]
        assert f";{two.path.as_uri()}\033\\" in out.split("\n")[-1]


class TestABracketInAFileName:
    """A file name with brackets shows as a line, not as raw Markdown."""

    def test_the_file_has_its_line(self) -> None:
        out = _drawn(_cited(_chunk("docs/f[1].md", "Bracket file")))
        assert out.split("\n")[-1].split() == [
            "[1]",
            "/r/docs/f[1].md:1",
            "Bracket",
            "file",
            "doc",
        ]


class TestAnEmptyKind:
    """A source with no type shows no type, and a heading with " · " stays whole."""

    def test_the_heading_counts_no_type_and_the_symbol_is_whole(self) -> None:
        source = _chunk("docs/a.md", "Intro · Overview")
        lines = _drawn(_cited(source), kind_of=lambda chunk: "").split("\n")
        assert lines[-2].startswith("Sources · 1 cited from 1 file ─")
        assert lines[-1] == "[1] /r/docs/a.md:1  Intro · Overview"

    def test_a_chunk_with_no_name_shows_no_symbol(self) -> None:
        lines = _drawn(_cited(_chunk("docs/a.md", None))).split("\n")
        assert lines[-1].split() == ["[1]", "/r/docs/a.md:1", "doc"]
        assert "anonymous" not in lines[-1]


class TestNoLineIsWiderThanTheTerminal:
    """Each line keeps to the width, counted in cells, at 40 to 200 columns."""

    QUESTION = (
        "日本語の質問はどのようにウォッチドッグタイマーがボードをリセットするか"
        "についてです。とても長い質問です。"
    )

    def _answer(self) -> Answer:
        files = [f"src/pkg{i}/mod.py" for i in range(9)] + [
            "tests/unit/test_x.py",
            "docs/ünïcode-日本語.md",
            "very/" + "long_directory_name/" * 6 + "file_with_a_long_name.py",
        ]
        chunks = [
            _chunk(files[i % 12], None if i == 3 else f"見出し_{i}", i + 1)
            for i in range(15)
        ]
        heading = (
            "How the watchdog timer resets the board when the firmware stops "
            "feeding it during the boot sequence"
        )
        blocks = (
            AnswerBlock("summary", parts=(AnswerPart("日本語の答え。", chunks[:8]),)),
            AnswerBlock(
                "prose", heading=heading, parts=(AnswerPart("Text.", chunks[8:]),)
            ),
        )
        return Answer(
            parts=tuple(p for b in blocks for p in b.parts),
            covered=True,
            sources=tuple(chunks),
            blocks=blocks,
        )

    @pytest.mark.parametrize("width", [40, 60, 80, 200])
    def test_each_line_fits(self, width: int) -> None:
        from rich.cells import cell_len

        answer = self._answer()
        markdown, cited = fmt.answer_text(
            answer,
            self.QUESTION,
            lambda c: c.path.as_uri(),
            kind_of=_kind,
            sources=False,
        )
        listed = fmt.source_list(True, cited, lambda c: c.path.as_uri(), _kind)
        for color in (False, True):
            out = term.compact(markdown, width=width, color=color, sources=listed)
            lines = [_plain(line) for line in out.split("\n")]
            assert max(cell_len(line) for line in lines) <= min(width, 80)
        assert lines[0].startswith("❯ 日本語") and lines[1].startswith("  ")

    def test_a_long_heading_wraps_and_rules_its_last_line(self) -> None:
        heading = "word " * 12
        lines = term.compact(f"### {heading}", width=40, color=False).split("\n")
        assert lines[0] == "word word word word word word word word"
        assert lines[1] == "word word word word " + "─" * 20


class TestFittedFooter:
    LINE = "12.9 s · claude-sonnet-5-5 · read 9 chunks · $0.036"

    def test_the_tip_follows_when_it_fits(self) -> None:
        assert term.fitted_footer(self.LINE, 200) == (
            f"{self.LINE}  --timing for the table"
        )

    def test_the_tip_goes_first(self) -> None:
        assert term.fitted_footer(self.LINE, 60) == self.LINE

    def test_the_model_goes_before_the_cost(self) -> None:
        assert term.fitted_footer(self.LINE, 40) == ("12.9 s · read 9 chunks · $0.036")

    def test_a_line_with_no_model_keeps_its_facts(self) -> None:
        line = "12.9 s · read 9 chunks · $0.036 · 2 pinned not read"
        assert term.fitted_footer(line, 30) == line[:29] + "…"

    def test_the_line_is_cut_at_the_edge(self) -> None:
        assert term.fitted_footer(self.LINE, 20) == self.LINE[:19] + "…"


class TestNumbers:
    @pytest.mark.parametrize(
        ("numbers", "shown"),
        [
            ([2], "[2]"),
            ([6, 1], "[1,6]"),
            ([3, 4, 5], "[3-5]"),
            ([7, 1, 3, 4], "[1,3-4,7]"),
        ],
    )
    def test_a_run_of_numbers_shows_its_ends(self, numbers, shown) -> None:
        assert term._numbers(numbers) == shown


class TestTheCreditOfTheSources:
    """The credit of a source is grey below the list, and no Markdown."""

    CREDIT = "Example *Wiki* [1], https://example.com/a_b_c"

    def _answer(self) -> Answer:
        return _cited(_chunk("wiki/a.md", "A"), _chunk("wiki/b.md", "B"))

    def test_the_compact_form_wraps_it_in_grey(self) -> None:
        answer = self._answer()
        sources = fmt.source_list(
            True, answer.sources, lambda c: "", credit_of=lambda path: self.CREDIT
        )
        shown = term.compact("Text", width=40, color=False, sources=sources)
        assert shown.split("\n")[-2:] == [
            "Credit: Example *Wiki* [1],",
            "https://example.com/a_b_c",
        ]
        grey = term.compact("Text", width=80, color=True, sources=sources)
        assert grey.split("\n")[-1] == f"\x1b[90mCredit: {self.CREDIT}\x1b[0m"

    def test_a_reply_of_a_chat_shows_it_as_it_is(self) -> None:
        text, _cites = fmt.format_chat(
            self._answer(),
            "q",
            lambda c: "https://example.com/p",
            brief=True,
            credit_of=lambda path: self.CREDIT,
        )
        assert text.endswith(f"\n\nCredit: {self.CREDIT}")
        shown = term.rendered(text, width=80, color=False)
        assert shown.split("\n")[-1] == f"Credit: {self.CREDIT}"
        grey = term.rendered(text, width=80, color=True, grey_sources=True)
        assert grey.split("\n")[-1] == f"\x1b[90mCredit: {self.CREDIT}\x1b[0m"

    def test_a_paragraph_of_an_answer_with_the_same_start_keeps_its_marks(
        self,
    ) -> None:
        shown = term.rendered("Credit: *you*", width=80, color=False)
        assert shown == "Credit: you"
