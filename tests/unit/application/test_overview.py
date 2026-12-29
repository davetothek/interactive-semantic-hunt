"""Test what ish says of a whole tree: the question, the table, the front pages."""

from pathlib import Path

import pytest

from ish.application.overview import (
    MAX_FOLDERS,
    MAX_PARTS,
    MAX_REQUESTS,
    PAGE_CHUNKS,
    READ_CHUNKS,
    THE_WHOLE,
    Contents,
    Part,
    asks_for_overview,
    front_pages,
    table,
    told,
)
from ish.application.ports.chunk_source import MAX_SOURCES, MAX_UNDER_CHARS
from ish.domain.chunk import Chunk
from ish.domain.match import Match


class TestTheQuestion:
    @pytest.mark.parametrize(
        "question",
        [
            "What does this tree do?",
            "what does this tree do",
            "WHAT DOES THIS TREE HOLD?",
            "what does this repository contain?",
            "what does the repo do?",
            "what is in this repo?",
            "what's in this project",
            "what\u2019s in this server?",
            "what is inside this index?",
            "what is this repository about?",
            "what is this project for?",
            "what is this code base?",
            "What is the purpose of this repository?",
            "give me an overview of this tree",
            "Can you give me a short overview of this tree, please?",
            "show me a summary of the project",
            "overview of this repo",
            "describe this repository",
            "please summarize this tree.",
            "explain the codebase",
            "tell me about this project",
            "tell me what this tree does",
            "tell me what is in this server",
            "  what   does this\ntree do ?! ",
            "what does this tree do? type:doc under:docs/",
        ],
    )
    def test_a_question_about_the_whole_tree(self, question: str) -> None:
        assert asks_for_overview(question)

    @pytest.mark.parametrize(
        "question",
        [
            "",
            "type:doc",
            "what does this tree walker do",
            "what does the tree view do",
            "what does the tree do",
            "what does the server do",
            "what does the index hold",
            "what is in this function",
            "what is in this file",
            "what does this project use for logging",
            "what does this repo do on a push",
            "what does this tree do and how does it start",
            "how does this project start",
            "what does this do",
            "where in this tree is the parser",
            "give me an overview of this parser",
            "describe this tree walker",
            "tell me about this project manager",
            "This is a chat.\n\nQ: hello\nA: hi\n\nQuestion: what does this tree do?",
        ],
    )
    def test_a_question_about_something_in_it(self, question: str) -> None:
        assert not asks_for_overview(question)


WIKI = Part("ish-wiki", 12_345, "The pages of the team.", under="/ish-wiki")
DOCS = Part("docs", 800, "The specifications.", under="/docs")
FIRMWARE = Part("firmware", 90, "The code of the board.", under="/firmware")


def folders(count: int) -> tuple[Part, ...]:
    """Return *count* folders, the largest first."""
    return tuple(
        Part(f"f{n:02}/", 100 - n, under=f"/f{n:02}") for n in range(1, count + 1)
    )


class TestTheTable:
    def test_each_source_says_what_it_holds_and_how_much(self) -> None:
        block = table(Contents("All of the team.", (WIKI, DOCS, FIRMWARE)))
        assert block is not None
        assert (block.kind, block.own) == ("table", True)
        assert [part.text for part in block.parts] == ["All of the team."]
        assert block.columns == ("Part", "What it holds", "Chunks")
        assert [row.cells for row in block.rows] == [
            ("`ish-wiki`", "The pages of the team.", "12,345"),
            ("`docs`", "The specifications.", "800"),
            ("`firmware`", "The code of the board.", "90"),
        ]
        assert all(row.cites == () and row.basis == "" for row in block.rows)

    def test_a_source_with_no_sentence_shows_its_labels(self) -> None:
        block = table(Contents(sources=(Part("docs", 1, labels=("specs", "hw")), WIKI)))
        assert block is not None
        assert block.rows[0].cells[1] == "Labels: specs, hw"

    def test_folders_have_no_column_that_is_empty(self) -> None:
        block = table(Contents(folders=folders(2)))
        assert block is not None
        assert block.parts == ()
        assert block.columns == ("Part", "Chunks")
        assert [row.cells for row in block.rows] == [("`f01/`", "99"), ("`f02/`", "98")]

    def test_the_last_row_counts_the_folders_it_leaves_out(self) -> None:
        block = table(Contents(folders=folders(MAX_FOLDERS + 3), other=4))
        assert block is not None
        assert len(block.rows) == MAX_FOLDERS + 2
        assert block.rows[-2].cells == ("other files", "4")
        assert block.rows[-1].cells == ("3 more folders", str(87 + 86 + 85))

    def test_one_folder_too_many_shows_as_itself(self) -> None:
        """A row that says "1 more folder" takes the place of that folder."""
        block = table(Contents(folders=folders(MAX_FOLDERS + 1)))
        assert block is not None
        assert block.rows[-1].cells == ("`f13/`", "87")

    def test_a_tree_with_sources_and_folders_shows_both(self) -> None:
        block = table(Contents(sources=(WIKI,), folders=folders(1), other=2))
        assert block is not None
        assert [row.cells for row in block.rows] == [
            ("`ish-wiki`", "The pages of the team.", "12,345"),
            ("`f01/`", "", "99"),
            ("other files", "", "2"),
        ]

    def test_a_narrowed_count_says_that_it_is_one(self) -> None:
        block = table(Contents(sources=(WIKI,), narrowed=True))
        assert block is not None
        assert block.columns[-1] == "Chunks that match"

    def test_a_server_with_no_source_shows_its_types(self) -> None:
        block = table(
            Contents("All.", types=(("code", 7), ("doc", 1_200), ("test", 0)))
        )
        assert block is not None
        assert block.columns == ("Type", "Chunks")
        assert [row.cells for row in block.rows] == [("doc", "1,200"), ("code", "7")]

    def test_the_types_give_way_to_a_part(self) -> None:
        block = table(Contents(sources=(WIKI,), types=(("code", 7),)))
        assert block is not None
        assert block.columns[0] == "Part"

    @pytest.mark.parametrize("held", [Contents(), Contents("All of the team.")])
    def test_nothing_counted_is_no_table(self, held: Contents) -> None:
        assert table(held) is None

    def test_the_words_of_a_server_are_cleaned(self) -> None:
        bad = Part("do`cs\x1b[2J", 1, "see\nhttps://me:secret@wiki.example.com/a")
        block = table(Contents("A\x1b]0;x\x07 tree", (bad,)))
        assert block is not None
        text = " ".join((block.parts[0].text, *block.rows[0].cells))
        assert text.isprintable()
        assert "secret" not in text
        assert "do'cs" in text


class TestWhatTheModelReads:
    """A model took a page that a search found for what a part is for."""

    @staticmethod
    def _told(*pages: str, brief: bool = False) -> str:
        block = table(Contents("All of the team.", (WIKI, DOCS), other=3))
        assert block is not None
        return told(block, pages, brief=brief)

    def test_it_reads_each_row_and_the_sentence(self) -> None:
        text = self._told("`docs`")
        assert "All of the team." in text
        assert "`ish-wiki` | The pages of the team. | 12,345" in text
        assert "Part | What it holds | Chunks" in text
        assert "other files | - | 3" in text

    def test_it_knows_that_the_reader_sees_the_table(self) -> None:
        text = self._told("`docs`")
        assert "already sees" in text
        assert "Do not repeat" in text
        assert "do not cite" in text
        assert "which tree" in text

    @pytest.mark.parametrize("brief", [True, False])
    def test_it_describes_only_a_part_whose_page_it_reads(self, brief: bool) -> None:
        _listed, asked = self._told("`docs`", "`docs`", brief=brief).split("- other")
        assert "front page of these parts: `docs`." in asked
        assert "ish-wiki" not in asked
        assert "Say nothing about any other part" in asked
        assert "do not say that it has no page" in asked
        assert "Never conclude from one part" in asked

    @pytest.mark.parametrize("brief", [True, False])
    def test_it_says_what_the_whole_is_for_only_from_the_page_of_the_whole(
        self, brief: bool
    ) -> None:
        without = self._told("`docs`", brief=brief)
        assert "write no sentence about the whole tree" in without
        assert ("leave summary empty" in without) is not brief
        alone = self._told(THE_WHOLE, brief=brief)
        assert "front page of the whole tree" in alone
        assert "these parts" not in alone
        assert "write no sentence about the whole tree" not in alone
        assert "leave summary empty" not in alone

    def test_a_brief_answer_has_one_place_for_every_part(self) -> None:
        """The instruction of a brief answer takes a summary of two sentences."""
        text = self._told("`ish-wiki`", "`docs`", brief=True)
        assert "Put one sentence for each of them in summary" in text
        assert "more than two sentences" in text


def page(path: str, line: int = 1) -> Match:
    return Match(
        Chunk(Path(path), "", "section", "markdown", path, line, line + 2), 0.5
    )


class Search:
    """A search below the paths of a request, which records each request."""

    def __init__(self, *found: Match) -> None:
        self.held = found
        self.asked: list[tuple[str, ...]] = []

    def __call__(self, under: str, count: int) -> list[Match]:
        assert len(under) <= MAX_UNDER_CHARS
        assert count == MAX_SOURCES
        names = tuple(under.split(","))
        self.asked.append(names)
        return [
            match
            for match in self.held
            if any(f"/{match.chunk.path}/".startswith(f"{name}/") for name in names)
        ][:count]

    @property
    def parts(self) -> list[list[str]]:
        """Return the directories that each request names the pages of."""
        return [
            list(dict.fromkeys(name.rpartition("/")[0] for name in names))
            for names in self.asked
        ]


def paths(found: list[tuple[Match, str]]) -> list[str]:
    return [match.chunk.path.as_posix() for match, _part in found]


def sources(count: int, name: str = "s") -> tuple[Part, ...]:
    return tuple(Part(f"{name}{n}", 1, under=f"/{name}{n}") for n in range(count))


def long_page(path: str, pieces: int = MAX_SOURCES) -> list[Match]:
    return [page(path, 10 * n + 1) for n in range(pieces)]


class TestTheFrontPages:
    """Each part took a request of its own, and a server takes 2 s for each."""

    def test_each_part_gives_its_own_and_not_the_best_ranked(self) -> None:
        search = Search(
            page("docs/README.md", 9),
            page("docs/README.md"),
            page("docs/deep.md"),
            page("ish-wiki/Home.md"),
            page("firmware/index.adoc"),
        )
        found = front_pages(Contents(sources=(WIKI, DOCS, FIRMWARE)), search)
        # Each part has its first piece before a part has a second.
        assert paths(found) == [
            "ish-wiki/Home.md",
            "docs/README.md",
            "firmware/index.adoc",
            "docs/README.md",
        ]
        assert [match.chunk.start_line for match, _part in found] == [1, 1, 1, 9]
        assert [part for _match, part in found] == [
            "`ish-wiki`",
            "`docs`",
            "`firmware`",
            "`docs`",
        ]

    def test_one_request_asks_for_the_page_of_every_part(self) -> None:
        search = Search(page("docs/README.md"))
        held = Contents(
            sources=(WIKI, DOCS, FIRMWARE), folders=folders(2), other=3, root=""
        )
        assert paths(front_pages(held, search)) == ["docs/README.md"]
        assert search.parts == [
            ["", "/ish-wiki", "/docs", "/firmware", "/f01", "/f02"],
        ]

    def test_a_readme_comes_before_an_index_and_one_page_is_enough(self) -> None:
        search = Search(page("docs/index.md"), page("docs/README.md"))
        found = front_pages(Contents(sources=(DOCS,)), search)
        assert paths(found) == ["docs/README.md"]

    def test_a_long_page_gives_its_start(self) -> None:
        lines = reversed(long_page("docs/README.md", 9))
        found = front_pages(Contents(sources=(DOCS,)), Search(*lines))
        assert [match.chunk.start_line for match, _part in found] == [
            10 * n + 1 for n in range(PAGE_CHUNKS)
        ]

    def test_a_page_below_the_top_of_a_part_is_not_its_front_page(self) -> None:
        search = Search(page("docs/a/README.md"), page("docs/api.md"))
        assert front_pages(Contents(sources=(DOCS,)), search) == []
        assert len(search.asked) == 1

    def test_a_name_in_another_form_of_unicode_is_the_same_part(self) -> None:
        """A disk can give the letter and its mark as two characters."""
        part = Part("caf\u00e9", 1, under="/caf\u00e9")
        found = front_pages(
            Contents(sources=(part,)),
            lambda under, count: [page("cafe\u0301/README.md")],
        )
        assert [name for _match, name in found] == ["`caf\u00e9`"]

    def test_a_long_page_does_not_crowd_out_the_page_of_another_part(self) -> None:
        search = Search(
            *long_page("ish-wiki/README.md"),
            *long_page("docs/README.md"),
            page("firmware/README.md"),
        )
        found = front_pages(Contents(sources=(WIKI, DOCS, FIRMWARE)), search)
        assert {part for _match, part in found} == {
            "`ish-wiki`",
            "`docs`",
            "`firmware`",
        }
        # Each request leaves out the parts that a reply gave.
        assert search.parts == [
            ["/ish-wiki", "/docs", "/firmware"],
            ["/docs", "/firmware"],
            ["/firmware"],
        ]

    def test_a_full_reply_that_gives_every_part_ends_the_requests(self) -> None:
        search = Search(page("docs/README.md"), *long_page("ish-wiki/README.md"))
        front_pages(Contents(sources=(WIKI, DOCS)), search)
        assert len(search.asked) == 1

    def test_the_requests_are_bounded(self) -> None:
        search = Search(*(m for n in range(12) for m in long_page(f"s{n}/README.md")))
        found = front_pages(Contents(sources=sources(12)), search)
        assert len(search.asked) == MAX_REQUESTS
        assert len({part for _match, part in found}) == MAX_REQUESTS

    def test_the_parts_are_bounded(self) -> None:
        search = Search()
        assert front_pages(Contents(sources=sources(40)), search) == []
        assert [len(parts) for parts in search.parts] == [MAX_PARTS]

    def test_long_names_split_the_request_at_what_a_server_takes(self) -> None:
        many = sources(12, "a-long-name-" * 8)
        search = Search(*(page(f"{part.name}/README.md") for part in many))
        found = front_pages(Contents(sources=many), search)
        assert len({part for _match, part in found}) == 12
        assert 1 < len(search.asked) <= MAX_REQUESTS

    def test_a_name_that_no_request_holds_is_left_out(self) -> None:
        long = Part("x" * MAX_UNDER_CHARS, 1, under=f"/{'x' * MAX_UNDER_CHARS}")
        search = Search(page("docs/README.md"))
        found = front_pages(Contents(sources=(long, DOCS)), search)
        assert paths(found) == ["docs/README.md"]

    def test_the_files_beside_the_folders_give_the_page_of_the_tree(self) -> None:
        search = Search(page("README.md"), page("f01/README.md"))
        found = front_pages(Contents(folders=folders(1), other=3), search)
        assert paths(found) == ["README.md", "f01/README.md"]
        assert [part for _match, part in found] == [THE_WHOLE, "`f01/`"]

    def test_a_tree_inside_a_source_names_its_own_page(self) -> None:
        search = Search(page("docs/spec/README.md"))
        held = Contents(other=3, root="/docs/spec")
        assert front_pages(held, search) == [(page("docs/spec/README.md"), THE_WHOLE)]

    def test_a_server_with_no_source_gives_the_page_of_its_tree(self) -> None:
        search = Search(page("README.md"), page("a/README.md"))
        found = front_pages(Contents(types=(("doc", 2),)), search)
        assert paths(found) == ["README.md"]
        assert len(search.asked) == 1

    def test_the_session_says_how_a_path_shows(self) -> None:
        """A tree of this machine finds a file by its whole path."""
        search = Search(page("docs/README.md"))
        held = Contents(
            sources=(DOCS,), path_of=lambda path: f"/docs/{path.name.upper()}"
        )
        assert front_pages(held, search) == []

    def test_what_the_model_reads_is_bounded(self) -> None:
        lines = [page(f"s{n}/README.md", line) for n in range(12) for line in (1, 5, 9)]
        found = front_pages(Contents(sources=sources(12)), Search(*lines))
        assert len(found) == READ_CHUNKS
        assert len(set(paths(found))) == 12

    def test_a_name_that_the_filter_cannot_take_is_left_out(self) -> None:
        held = Contents(sources=(Part("a,b", 1, under="/a,b"), DOCS))
        search = Search(page("docs/README.md"))
        assert paths(front_pages(held, search)) == ["docs/README.md"]
        assert search.parts == [["/docs"]]

    def test_a_filter_of_the_person_names_the_places(self) -> None:
        """A page outside of what a person asked for is no part of the answer."""
        search = Search(page("docs/README.md"), page("docs/api/README.md"))
        held = Contents(folders=folders(1), under="docs/api/,^/f01", narrowed=True)
        found = front_pages(held, search)
        assert [(m.chunk.path.as_posix(), part) for m, part in found] == [
            ("docs/api/README.md", "`docs/api/`")
        ]
        assert search.parts == [["/docs/api", "/f01"]]

    def test_a_filter_for_a_folder_of_names_reads_the_sources_in_it(self) -> None:
        inside = Part("kit/tools", 1, under="/kit/tools")
        search = Search(page("kit/tools/README.md"), page("docs/README.md"))
        held = Contents(sources=(DOCS, inside), under="kit", narrowed=True)
        found = front_pages(held, search)
        assert [part for _match, part in found] == ["`kit/tools`"]
        assert search.parts == [["/kit", "/kit/tools"]]

    def test_a_filter_that_names_the_root_narrows_nothing(self) -> None:
        search = Search(page("docs/README.md"))
        held = Contents(sources=(DOCS,), under="/", narrowed=True)
        assert paths(front_pages(held, search)) == ["docs/README.md"]
