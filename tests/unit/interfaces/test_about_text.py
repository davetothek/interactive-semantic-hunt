"""Test ``/about`` as every chat runs it: its text, and what it leaves alone."""

from types import SimpleNamespace
from typing import Any

import pytest

from ish.application.about import About, describe, doc_from
from ish.application.filters import Filters
from ish.application.overview import Contents, Part
from ish.application.ports.chunk_source import ChunkSourceError
from ish.application.ports.vector_store import StoreUnreadable
from ish.interfaces.conversation import CHAT_COMMANDS, Conversation, about
from ish.interfaces.format import citations, format_about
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


class _Session:
    """Say what a tree holds, and record what each call asked."""

    settings = Settings()
    place = "/tree"

    def chat_store(self) -> None:
        return None

    def __init__(self, fails: Exception | None = None) -> None:
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.fails = fails

    def described(self, line: str = "", **narrowing: Any) -> About:
        self.asked.append((line, narrowing))
        if self.fails:
            raise self.fails
        return describe(WHOLE, read)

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

        assert said == format_about(describe(WHOLE, read))
        assert session.asked == [("docs", {"lang": ("python",), "under": "docs"})]
        assert (list(chat.turns), chat.last, chat.filters, chat.pins) == before

    def test_the_list_of_the_commands_has_it(self) -> None:
        (command,) = [c for c in CHAT_COMMANDS if c.name == "/about"]

        # Enter on the command in the list runs it.
        assert command.argument == ""
        assert "/about NAME" in command.description
