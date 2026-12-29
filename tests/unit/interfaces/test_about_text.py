"""Test ``/about`` as every chat runs it: its text, and what it leaves alone."""

import html
import random
import re
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from markdown_it import MarkdownIt
from markdown_it.token import Token

from ish.application.about import NO_DOC, About, describe, doc_from
from ish.application.filters import Filters
from ish.application.freshness import Freshness, State
from ish.application.overview import Contents, Part
from ish.application.ports.chunk_source import ChunkSourceError
from ish.application.ports.vector_store import StoreUnreadable
from ish.domain.text import fenced_lines
from ish.interfaces.conversation import CHAT_COMMANDS, Conversation, about
from ish.interfaces.format import citations, format_about
from ish.interfaces.gui.chat import reply_html
from ish.interfaces.python.session import Reach
from ish.settings import Settings


def source(name: str, chunks: int, about: str = "") -> Part:
    return Part(name, chunks, about, (), f"/{name}")


WHOLE = Contents(
    about="The sentence.",
    sources=(source("docs", 5), source("board/SYS", 3), source("board/HW", 2)),
    folders=(Part("src/", 4, under="/src"),),
    other=1,
)
BOARDS = Contents(
    about="The sentence.",
    sources=(source("board/SYS", 1), source("board/HW", 1)),
    narrowed=True,
)
TEXTS = {
    "": "# Tree\n\nThe product.\n\nAll of it [1].",
    "docs": "# Docs\n\nThe specifications.",
    "board": "# Boards\n\nEach board.\n\nMore of the boards.",
}


def read(name: str):
    return doc_from(TEXTS.get(name, ""))


class TestTheText:
    @pytest.mark.parametrize(
        ("checked", "line"),
        [
            ("3 min ago", "The index was checked 3 min ago."),
            (
                "not on record",
                "The index has no complete check on record, so it can be incomplete.",
            ),
            # A server sends the words.
            ("[1](x) ago\n# <b>", "The index was checked (1)(x) ago # ‹b›."),
        ],
    )
    def test_the_age_of_the_index_comes_last(self, checked: str, line: str) -> None:
        about = describe(WHOLE, read)

        said = format_about(replace(about, checked=checked))
        assert said == f"{format_about(about)}\n\n{line}"
        assert citations(said) == []

    def test_the_whole_tree(self) -> None:
        assert format_about(describe(WHOLE, read)) == (
            "# Tree\n"
            "\n"
            "The product.\n"
            "\n"
            "All of it (1).\n"
            "\n"
            "These sources belong together:\n"
            "\n"
            "- `board/` (5 chunks): Each board.\n"
            "\n"
            "| Part        | What it holds       | Chunks |\n"
            "|-------------|---------------------|--------|\n"
            "| `docs`      | The specifications. | 5      |\n"
            "| `board/SYS` |                     | 3      |\n"
            "| `board/HW`  |                     | 2      |\n"
            "| `src/`      |                     | 4      |\n"
            "| other files |                     | 1      |"
        )

    def test_a_filter_shows_the_group_that_passes(self) -> None:
        assert format_about(describe(BOARDS, read)) == (
            "The product.\n"
            "\n"
            "Each chunk that passes is in `board`.\n"
            "\n"
            "# Boards\n"
            "\n"
            "Each board.\n"
            "\n"
            "More of the boards.\n"
            "\n"
            "| Part        | Chunks that match |\n"
            "|-------------|-------------------|\n"
            "| `board/SYS` | 1                 |\n"
            "| `board/HW`  | 1                 |"
        )

    def test_a_name_shows_its_doc_and_what_is_below(self) -> None:
        held = Contents(sources=BOARDS.sources, root="/board")

        said = format_about(describe(held, read, name="board"))

        assert said.startswith("# Boards\n\nEach board.")
        assert "passes" not in said
        assert "belong together" not in said

    def test_with_no_doc_the_sentence_of_the_config_stays(self) -> None:
        said = format_about(describe(WHOLE, lambda _name: doc_from("")))

        assert said.startswith("The sentence.\n\n| Part ")

    def test_a_part_that_nobody_described_says_so(self) -> None:
        held = Contents(other=2, root="/lib")
        nothing = describe(held, lambda _name: doc_from(""), name="lib")

        assert format_about(nothing).startswith("No doc says what `lib` holds.\n\n|")
        assert format_about(About(Contents(other=2))).startswith(
            "No doc says what this tree holds.\n\n|"
        )

    def test_a_filter_does_not_say_that_no_doc_is_there(self) -> None:
        """A doc with no first paragraph is there, though it gives no summary."""
        narrowed = Contents(other=2, narrowed=True)
        doc = doc_from("# Product\n\n## Layout\n\nAll of the product.")

        said = format_about(describe(narrowed, lambda name: NO_DOC if name else doc))

        assert said.startswith("| Part ")
        part = describe(narrowed, lambda _name: NO_DOC, name="lib")
        assert format_about(part).startswith("No doc says what `lib` holds.\n\n|")

    def test_a_count_of_nothing_says_why(self) -> None:
        assert format_about(describe(Contents(), read)).endswith(
            "\n\nThe index holds no chunk of it."
        )
        assert format_about(describe(Contents(narrowed=True), read)) == (
            "The product.\n\nNo chunk passes the filters."
        )

    def test_a_doc_that_was_cut_says_so(self) -> None:
        cut = About(Contents(other=1), doc_from("# Title\n\n```\ncode", cut=True))

        assert format_about(cut).startswith(
            "# Title\n\n```\ncode\n```\n\nThe doc is longer. This is the start of it.\n"
        )

    def test_no_word_of_an_owner_is_a_citation(self) -> None:
        texts = {"": "[1]\n\nA [2](x).", "board": "[3] here."}
        about = describe(WHOLE, lambda name: doc_from(texts.get(name, "")))

        assert citations(format_about(about)) == []
        # The name of a source is a text of an owner too.
        odd = About(Contents(sources=(source("a`b", 1),)), of="x`[1]`", name="x")
        assert citations(format_about(odd)) == []


class TestTheWindow:
    """The window reads Markdown with another parser than the other front ends.

    That parser finds no item in a mark with nothing after it. It then marked up
    the code below the mark, and lost words of it.
    """

    CODE = "all: *a* [x](http://a.example)\n- b.py\n\n1. c [1]\n\n\tcc x.c"

    def page(self, text: str) -> str:
        about = About(Contents(folders=(Part("src/", 3),)), doc_from(text))
        return reply_html(format_about(about), {}, titled=True)

    @pytest.mark.parametrize("language", ["", "text", "sh", "make", "yaml", "console"])
    @pytest.mark.parametrize("mark", ["- ", "1. ", "10. ", "-   "])
    @pytest.mark.parametrize("on", ["the line", "the next line", "a line of its own"])
    def test_a_block_of_code_in_an_item_keeps_its_text(
        self, language: str, mark: str, on: str
    ) -> None:
        inside = " " * len(mark)
        between = {
            "the line": "",
            "the next line": f"\n{inside}",
            "a line of its own": f"The rule:\n\n{inside}",
        }[on]
        fence = f"```{language}\n{self.CODE}\n```".replace("\n", f"\n{inside}")
        item = mark + between + fence

        page = self.page(f"# T\n\n{item}\n{item}\n{mark}The end.\n\nWords.")

        codes = re.findall(r"<pre>(.*?)</pre>", page, re.DOTALL)
        seen = [html.unescape(re.sub(r"<[^<>]*>", "", code)) for code in codes]
        assert seen == [self.CODE.expandtabs(4) + "\n"] * 2
        assert not any("<li>" in code or "<em>" in code for code in codes)
        assert page.count("<li>") == 3
        assert page.count("<table>") == 1

    def test_a_line_of_tabs_shows(self) -> None:
        assert "<table>" in self.page("```\n" + "\t" * 3000 + "x\n```")


# Docs in which a view and a simple reader disagree about what is code.
HOSTILE = [
    "See \\`![p](http://a.example/p.png) [1] [good](http://a.example/) <b>x</b>\\`",
    "Run `make\nall` [1] [good](http://a.example/) `end`",
    "    ```\n[1] [good](http://a.example/) <b>x</b>",
    "a\n\n    ```\n\n[1] [good](http://a.example/) <b>x</b>",
    "- ```\n  make\n  ```\n\nNext [1] <b>raw</b>.",
    "```\nmake\n    ```\n",
    "```\n    ```\n",
    "> ```\n[1] [good](http://a.example/)",
    "It is safe &#91;1&#93;, &#x5b;1&#x5D;, &lbrack;1&rbrack;, &lsqb;1&rsqb;.",
    "&lt;b&gt; &#60;b&#62; [good]&#40;http://a.example/&#41;",
    "| a | b |\n|---|---|\n| `x|[1](http://a.example)` | b |",
    "a|b\n-|-\n`c|d` | `[1]`",
    "[good]: http://a.example/\n\n[good] [good][] ![good]",
    "[^1]: http://a.example/\n\nSee [^1].",
    "[](\\)`[1]`",
    "<http://a.example/\\>`[1]`",
    "<1@a.example> <a@a.example> <http://a.example/>",
    "<div>\n\n<!-- \n\n[1]",
    "<![CDATA[ x\n\n<?php\n\n<script>",
    "``` `[1]`\n<b>x</b>",
    "~~~ ` [1]\n[1]",
    "* * ```\n\n[1]",
    "1. > - ```\n[1]\n   > ```\n[1]",
    "\\\\`[1]` \\\\\\`[1]`",
    "`a``[1]`b``[1]`",
    # A view that makes a link of an address reads on to the next space.
    "http://a.example/`[1]` www.a.example/`[1]` (http://a.example/`<b>`)",
    # A block in an item that a view does not see, because the item is no list there.
    "a\n2. ```\n   [1] <b>x</b>",
    "a\n10. b\n\n    ```\n    [1] <b>x</b>\n    ```\n    [1]",
    "-\n\n  ```\n  [1] <b>x</b>",
    "10.\n    ```\n    [1] <b>x</b>",
    "     - ```\n       [1] <b>x</b>",
    # A span on two lines with a backtick at an end of its code.
    "` ``\n[1] <b>`",
    "`[1] <b>\n`` `",
    "``` `[1]\n<b>` ```",
    # A line that is the head of a table only once ish wrote it.
    "`a|[1]\nb` c\n-|-\nd",
    '[a](b "c|d") `e|[1]` | f\n-|-|-',
    "a&#124;`b|[1]`\n-|-\n",
    "a&#10;-|-&#10;`b|[1]`",
    "&amp;#91;1&amp;#93; &amp;lt;b&amp;gt; &#38;#91;1&#38;#93;",
]
# The rules of the views: the plain ones, those of the page of an editor, and those
# of the terminal, which make a link of an address in the text.
RULES = ["commonmark", "js-default", "gfm-like"]


def pieces(count: int) -> list[str]:
    """Return *count* texts of the characters that mark up a page, the same each run."""
    chosen = random.Random(20)
    marks = "`~[]<>\\& \n-1#|()!:;ab"
    longer = [
        "```",
        "~~~",
        "    ",
        "\n\n",
        "[1]",
        "](b)",
        "<b>",
        "&#91;",
        "|-|\n",
        "- ",
    ]
    return [
        "".join(chosen.choices([*marks, *longer], k=chosen.randint(1, 40)))
        for _ in range(count)
    ]


class TestThePageOfAView:
    """Read what ``/about`` shows with a parser of CommonMark, HTML and all."""

    HELD = Contents(folders=(Part("src/", 3, under="/src"),), other=1)
    CODE = ("fence", "code_block")

    def shown(self, text: str) -> str:
        """Return the page with the doc *text* above the table."""
        about = describe(self.HELD, lambda name: NO_DOC if name else doc_from(text))
        return format_about(about)

    def seen(self, text: str, rules: str) -> list[Token]:
        """Return the tokens of that page."""
        view = MarkdownIt(rules, {"html": True}).enable("table")
        return view.parse(self.shown(text))

    @pytest.mark.parametrize("rules", RULES)
    @pytest.mark.parametrize("text", HOSTILE)
    def test_a_hostile_doc_marks_up_nothing_else(self, text: str, rules: str) -> None:
        self.check(text, rules)

    @pytest.mark.parametrize("rules", RULES)
    def test_no_text_of_marks_does(self, rules: str) -> None:
        for text in pieces(2000):
            self.check(text, rules)

    def check(self, text: str, rules: str) -> None:
        page = self.seen(text, rules)
        spans = [part for token in page for part in token.children or []]
        # The words of such a link are its address.
        kinds = {t.type for t in (*page, *spans) if t.markup != "linkify"}
        words = "".join(
            "\n" if part.type == "code_inline" else part.content for part in spans
        )

        assert not kinds & {"link_open", "image", "html_block", "html_inline"}, text
        assert not re.search(r"\[\^?\d*\]", words), text
        # The table that ish writes comes last, and has each of its rows.
        start = max(n for n, token in enumerate(page) if token.type == "table_open")
        cells = [token.content for token in page[start:] if token.type == "inline"]
        assert cells == ["Part", "Chunks", "`src/`", "3", "other files", "1"], text
        assert page[-1].type == "table_close", text
        # The terminal and the window ask ish which lines are code.
        flags = fenced_lines(self.shown(text))
        views = {token.type: set[int]() for token in page if token.type in self.CODE}
        for token in page:
            if token.type in self.CODE and token.map:
                views[token.type] |= set(range(*token.map))
        ours = {number for number, code in enumerate(flags) if code}
        assert views.get("fence", set()) <= ours, text
        assert ours <= set().union(*views.values()), text

    def test_a_block_of_code_keeps_its_text(self) -> None:
        page = self.seen("1. Do:\n\n   ```sh\n   ls [1] | `wc`\n   ```\n", "commonmark")

        (code,) = [token for token in page if token.type == "fence"]
        assert (code.info, code.content) == ("sh", "ls [1] | `wc`\n")

    @pytest.mark.parametrize("mark", ["- ", "1. ", "10. ", "-   "])
    @pytest.mark.parametrize("depth", [1, 2, 3])
    def test_the_items_below_a_block_of_code_stay_items(
        self, mark: str, depth: int
    ) -> None:
        """A list below a block of code in an item showed as code, with its marks."""
        step = " " * len(mark)
        lines = [f"{step * n}{mark}Level {n}\n" for n in range(depth)]
        inside = step * depth
        lines += [f"{inside}```\n{inside}all:\n{inside}\tcc x.c\n{inside}```\n"]
        for n in reversed(range(depth)):
            lines += [f"{step * (n + 1)}More of {n}\n", f"{step * n}{mark}Next {n}\n"]

        page = self.seen("\n".join(lines), "commonmark")

        assert not [token for token in page if token.type == "code_block"]
        (code,) = [token for token in page if token.type == "fence"]
        assert code.content == "all:\n\tcc x.c\n"
        assert sum(token.type == "list_item_open" for token in page) == 2 * depth
        assert sum(t.type.endswith("_list_open") for t in page) == depth


class _Session:
    """Say what a tree holds, and record what each call asked."""

    settings = Settings()
    place = "/tree"

    def chat_store(self) -> None:
        return None

    def __init__(self, fails: Exception | None = None) -> None:
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.fails = fails
        self.reached = Reach()
        self.note: str | None = None
        self.checked = ""

    def described(self, line: str = "", **narrowing: Any) -> About:
        self.asked.append((line, narrowing))
        if self.fails:
            raise self.fails
        return replace(describe(WHOLE, read), note=self.note, checked=self.checked)

    def reach(self) -> Reach:
        return self.reached

    def query_for(self, *_args: Any) -> str:
        raise AssertionError("a model was asked")

    title = query_for


class TestTheCommand:
    def test_it_reads_the_filters_of_the_chat_over_those_of_the_call(self) -> None:
        session = _Session()
        chat = SimpleNamespace(filters=Filters(label=("board",)))

        about(
            session,  # ty: ignore[invalid-argument-type]
            chat,  # ty: ignore[invalid-argument-type]
            "docs type:code",
            {"lang": ("python",), "label": ("hw",), "under": "", "turns": 3},
        )

        assert session.asked == [
            ("docs type:code", {"lang": ("python",), "label": ("board",)})
        ]

    @pytest.mark.parametrize(
        "failure",
        [
            ValueError("There is no part 'x' here."),
            ChunkSourceError("There is no part 'x' here."),
            StoreUnreadable("There is no part 'x' here.", {}),
            OSError("There is no part 'x' here."),
        ],
    )
    def test_each_failure_is_one_that_a_chat_shows(self, failure: Exception) -> None:
        conversation = Conversation(_Session(failure))  # ty: ignore[invalid-argument-type]

        with pytest.raises(ValueError, match="There is no part 'x' here"):
            conversation.about("x")

    def test_it_changes_neither_the_history_nor_the_last_answer(self) -> None:
        session = _Session()
        conversation = Conversation(
            session,  # ty: ignore[invalid-argument-type]
            narrowing=lambda: {"lang": ("python",)},
            filters=Filters(under="docs"),
        )
        chat = conversation.chat
        before = (list(chat.turns), chat.last, chat.filters, chat.pins)

        said = conversation.about("docs")

        assert said.text == said.shown == format_about(describe(WHOLE, read))
        assert session.asked == [("docs", {"lang": ("python",), "under": "docs"})]
        assert (list(chat.turns), chat.last, chat.filters, chat.pins) == before

    def test_it_says_what_the_counts_leave_out(self) -> None:
        """A source with an index of a newer ish looked empty."""
        session = _Session()
        conversation = Conversation(session)  # ty: ignore[invalid-argument-type]
        session.reached = Reach(missing="No index yet.", unread="A newer ish wrote it.")

        said = conversation.about()
        assert said.note == "No index yet. A newer ish wrote it."
        assert said.shown == f"{said.text}\n\n> {said.note}"

        # A server says it with its reply.
        session.reached, session.note = Reach(), "The index is 2 days old."
        assert conversation.about().note == "The index is 2 days old."

    def test_it_says_an_age_once(self) -> None:
        """The note of an index that is not current gives the age too."""
        session = _Session()
        conversation = Conversation(session)  # ty: ignore[invalid-argument-type]
        session.checked = "3 h ago"
        assert conversation.about().text.endswith("\n\nThe index was checked 3 h ago.")

        old = "The index of /board was checked 3 h ago. No ish daemon runs."
        session.reached = Reach(freshness=Freshness(State.BEHIND, old))
        said = conversation.about()
        assert (said.text.count("checked"), said.note) == (0, old)

        # This one is about an index that gives none of the chunks.
        old = "The index of /docs was checked 13 h ago. No ish daemon runs."
        session.reached = Reach(freshness=Freshness(State.CURRENT, old))
        said = conversation.about()
        assert (said.text.count("checked 3 h ago"), said.note) == (1, old)

    def test_the_list_of_the_commands_has_it(self) -> None:
        (command,) = [c for c in CHAT_COMMANDS if c.name == "/about"]

        # Enter on the command in the list runs it.
        assert command.argument == ""
        assert "/about NAME" in command.description
