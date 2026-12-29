"""Test the docs of a tree: which file each part reads, and what a call shows."""

import os
import time
from pathlib import Path

import pytest

from ish.application.about import (
    MAX_DOC_BYTES,
    MAX_DOC_CHARS,
    MAX_NAMES,
    MAX_SUMMARY_CHARS,
    NO_DOC,
    Docs,
    describe,
    doc_from,
    no_part,
    shown,
    summary_of,
)
from ish.application.files import Files, Within
from ish.application.overview import MAX_FOLDERS, Contents, Part

WIKI = "# Wiki\n\nNotes of the team.\n\nMore of the wiki.\n"
BOARD = "# Boards\n\nEach board of the product.\n\nMore of the boards.\n"


def write(top: Path, files: dict[str, str]) -> Path:
    """Write each of *files* below *top*, and return *top*."""
    for name, text in files.items():
        path = top / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return top


class TestTheSummary:
    @pytest.mark.parametrize(
        ("text", "summary"),
        [
            (WIKI, "Notes of the team."),
            (
                "Notes with no title.\nOne line more.\n\nRest.",
                "Notes with no title. One line more.",
            ),
            ("Title\n=====\n\nWords below.\n", "Words below."),
            ("Title\n-----\nWords below.\n", "Words below."),
            ("---\ntitle: x\n---\n\n# Title\n\nWords.\n", "Words."),
            ("# Title\n\n![Logo](logo.png)\n\n<!-- a note -->\n\nWords.\n", "Words."),
            ("# Title\n\n[![CI](a.png)](b)\n\nWords.\n", "Words."),
            ("# Title\n\n```\ncode\n\nmore\n```\n\nWords.\n", "Words."),
            ("# Title\n\n- one\n- two\n\n> said\n\n| a |\n|---|\n\nWords.\n", "Words."),
            ("# Title\n\nWords.\n- one\n", "Words."),
            # The words of a later section describe that section alone.
            ("# Title\n\n## Parts\n\nThe parts.\n", ""),
            ("# Title\n", ""),
            ("", ""),
        ],
    )
    def test_the_first_paragraph_below_the_title_is_the_summary(
        self, text: str, summary: str
    ) -> None:
        assert summary_of(text) == summary

    def test_a_long_paragraph_is_cut_at_a_word(self) -> None:
        summary = summary_of(f"# Title\n\n{'word ' * 400}\n")

        assert len(summary) <= MAX_SUMMARY_CHARS
        assert summary.endswith("word...")

    def test_a_long_paragraph_of_one_word_is_cut_too(self) -> None:
        summary = summary_of("x" * 5000)

        assert summary == "x" * (MAX_SUMMARY_CHARS - 3) + "..."


class TestTheText:
    def test_a_control_character_is_taken_out(self) -> None:
        doc = doc_from("a\x1b[2Jb\x00c\u202ed\x0ce\u00a0f\n\tg\r\nh\u2028i\n")

        assert doc.text == "a[2Jbcd e f\n\tg\nh i"
        assert not doc.cut

    def test_a_long_text_is_cut_at_the_end_of_a_line(self) -> None:
        doc = doc_from("0123456789\n" * 5000)

        assert doc.cut
        assert MAX_DOC_CHARS - 11 <= len(doc.text) <= MAX_DOC_CHARS
        assert doc.text.endswith("\n0123456789")

    def test_a_long_line_is_cut_in_the_line(self) -> None:
        doc = doc_from("x" * (MAX_DOC_CHARS + 1))

        assert doc.cut
        assert len(doc.text) == MAX_DOC_CHARS

    def test_a_text_that_was_cut_before_stays_marked(self) -> None:
        assert doc_from("short", cut=True).cut

    def test_a_text_of_spaces_is_no_doc(self) -> None:
        assert doc_from(" \n\x00\n") == NO_DOC
        assert not doc_from(" \n")


class TestTheShownText:
    def test_the_marks_of_a_page_stay(self) -> None:
        text = (
            "# Title\n\n## Part\n\n- one\n- *two*\n\n| a | b |\n|---|---|\n| 1 | 2 |"
            "\n\nUse `x[1]` here.\n\n```c\nint a[1];\n<b>\n```\n\nEnd."
        )

        assert shown(text) == text

    @pytest.mark.parametrize(
        ("text", "seen"),
        [
            # No mark reads as a citation, a footnote, or a definition of one.
            ("See [1] and [^2].", "See (1) and (^2)."),
            ("[[1]]", "((1))"),
            ("[^1]: a note", "(^1): a note"),
            ("[docs]: https://a.example", "(docs): https://a.example"),
            ("[text][1]", "(text)(1)"),
            # A link names where it leads, and a picture is its words.
            ("[boot](boot.md)", "boot (boot.md)"),
            ('[boot](<boot.md> "The title")', "boot (boot.md)"),
            ("[1](https://a.example)", "1 (https://a.example)"),
            ("[https://a.example](https://a.example)", "https://a.example"),
            ("![Logo](logo.png)", "Logo (logo.png)"),
            ("![](logo.png)", "logo.png"),
            ("[![CI](a.png)](b)", "(CI (a.png))(b)"),
            ("<https://a.example/x>", "https://a.example/x"),
            # A tag shows as text.
            ("a <b>bold</b> <!-- x --> 1 < 2", "a ‹b›bold‹/b› ‹!-- x --› 1 < 2"),
            ("<script\nsrc=x>", "‹script\nsrc=x›"),
            # A mark in a code span that no run closes is outside of code.
            ("a ` b [1]", "a ` b (1)"),
        ],
    )
    def test_a_mark_that_misleads_is_written_as_words(
        self, text: str, seen: str
    ) -> None:
        assert shown(text) == seen

    @pytest.mark.parametrize(
        "piece",
        [
            "[",
            "]",
            "[a](",
            "[a](b ",
            "`a",
            "<a",
            "[a]( ",
            " ",
            "*",
            "* ",
            "> ",
            "|",
            "~",
        ],
    )
    def test_a_text_of_marks_takes_no_time(self, piece: str) -> None:
        text = (piece * MAX_DOC_CHARS)[:MAX_DOC_CHARS]
        long = f"[a](b{' ' * MAX_DOC_CHARS}"
        began = time.process_time()

        for hostile in (text, long):
            shown(hostile)
            summary_of(hostile)

        assert time.process_time() - began < 1

    @pytest.mark.parametrize(
        ("text", "seen"),
        [
            ("a\n\n```c\nint a[1];", "a\n\n```c\nint a[1];\n```"),
            ("a\n\n~~~~\n```\nb", "a\n\n~~~~\n```\nb\n~~~~"),
            # A fence in an item closes in the item.
            ("1. a\n\n   ```\n   b", "1. a\n\n   ```\n   b\n   ```"),
            # A quote ends its own fence.
            ("> ```\n> b", "> ```\n> b"),
            ("```\na\n```\n[1]", "```\na\n```\n(1)"),
        ],
    )
    def test_an_open_block_of_code_is_closed(self, text: str, seen: str) -> None:
        assert shown(text) == seen


class TestWhichFile:
    def docs(self, top: Path, **given) -> Docs:
        files = given.pop("files", Files())
        return Docs(top, files, **given)

    def test_a_tree_and_each_folder_has_a_doc(self, tmp_path: Path) -> None:
        top = write(
            tmp_path,
            {
                ".ish/about.md": WIKI,
                ".ish/about/src.md": "Source code.",
                ".ish/about/src/boot.md": "The boot code.",
                "tools/.ish/about.md": "The tools.",
                "tools/.ish/about/gen.md": "The generator.",
            },
        )
        read = self.docs(top)

        assert read("").text == WIKI.strip()
        assert read("src").text == "Source code."
        assert read("src/boot").text == "The boot code."
        assert read("tools").text == "The tools."
        assert read("tools/gen").text == "The generator."
        assert read("other") == NO_DOC

    def test_the_tree_that_was_opened_wins(self, tmp_path: Path) -> None:
        top = write(
            tmp_path / "repo",
            {
                ".ish/about/tools.md": "From the top.",
                "tools/.ish/about.md": "From the tools.",
            },
        )

        assert self.docs(top)("tools").text == "From the top."
        # A person who opens the folder reads the words of the folder.
        assert self.docs(top / "tools")("").text == "From the tools."

    def test_the_tree_above_says_what_a_folder_is(self, tmp_path: Path) -> None:
        top = write(
            tmp_path / "repo",
            {
                ".ish/about.md": WIKI,
                ".ish/about/src.md": "Source code.",
                ".ish/about/src/boot.md": "The boot code.",
                ".ish/about/boot.md": "Another boot folder, at the top.",
            },
        )
        read = self.docs(top / "src")

        assert read("").text == "Source code."
        assert read("boot").text == "The boot code."
        # The doc of the tree above is of that tree.
        assert self.docs(top / "lib")("") == NO_DOC

    def test_a_source_is_named_by_its_name(self, tmp_path: Path) -> None:
        wiki = write(tmp_path / "elsewhere", {".ish/about.md": "Its own words."})
        write(wiki, {".ish/about/guides.md": "Its guides."})
        top = write(
            tmp_path / "repo",
            {
                ".ish/about/board.md": BOARD,
                ".ish/about/board/SYS.md": "The system board.",
            },
        )
        files = Files(
            base=tmp_path / "names",
            places={wiki: "ish-wiki", tmp_path / "sys": "board/SYS"},
        )
        read = self.docs(top, files=files, sources=("ish-wiki", "board/SYS"))

        assert read("ish-wiki").text == "Its own words."
        assert read("ish-wiki/guides").text == "Its guides."
        assert read("board").text == BOARD.strip()
        assert read("board/SYS").text == "The system board."
        write(top, {".ish/about/ish-wiki.md": "From the top."})
        assert (
            self.docs(top, files=files, sources=("ish-wiki",))("ish-wiki").text
            == "From the top."
        )

    def test_a_place_inside_a_source_is_the_place_opened(self, tmp_path: Path) -> None:
        wiki = write(
            tmp_path / "elsewhere",
            {
                ".ish/about/guides.md": "Its guides.",
                "guides/.ish/about/boot.md": "How it boots.",
            },
        )
        files = Files(base=tmp_path / "names", places={wiki: "ish-wiki"})
        read = self.docs(
            wiki / "guides", files=files, sources=("ish-wiki",), place="ish-wiki/guides"
        )

        assert read("ish-wiki/guides").text == "Its guides."
        assert read("ish-wiki/guides/boot").text == "How it boots."

    @pytest.mark.parametrize("name", ["..", "../about", "a//b", ".", "a/./b", "a\0b"])
    def test_a_name_that_leads_out_has_no_doc(self, tmp_path: Path, name: str) -> None:
        top = write(tmp_path, {".ish/about.md": WIKI, ".ish/about/b.md": "b"})

        assert self.docs(top)(name) == NO_DOC

    def test_each_file_is_read_once(self, tmp_path: Path) -> None:
        top = write(tmp_path, {".ish/about.md": WIKI})
        read = self.docs(top)
        first = read("")
        (top / ".ish/about.md").unlink()

        assert read("") is first


class TestTheGate:
    def test_a_link_out_of_the_tree_is_not_followed(
        self, tmp_path: Path, caplog
    ) -> None:
        write(tmp_path / "out", {"secret.md": "secret"})
        top = write(tmp_path / "repo", {"README.md": "The front page."})
        (top / ".ish/about").mkdir(parents=True)
        (top / ".ish/about.md").symlink_to(tmp_path / "out/secret.md")
        (top / ".ish/about/src.md").symlink_to(top / "README.md")
        read = Docs(top, Files())

        assert read("") == NO_DOC
        assert str(top / ".ish/about.md") in caplog.text
        assert read("src").text == "The front page."

    def test_a_server_gives_no_doc_from_outside_what_it_serves(
        self, tmp_path: Path
    ) -> None:
        top = write(
            tmp_path / "repo",
            {".ish/about/src.md": "Private.", "src/.ish/about/boot.md": "Boot."},
        )
        served = top / "src"
        read = Docs(served, Files(), within=Within([served], Files()))

        assert Docs(served, Files())("").text == "Private."
        assert read("") == NO_DOC
        assert read("boot").text == "Boot."

    def test_a_file_that_cannot_be_read_is_said_once(
        self, tmp_path: Path, caplog
    ) -> None:
        top = write(tmp_path, {".ish/about.md": WIKI})
        (top / ".ish/about.md").write_bytes(b"caf\xe9")

        assert Docs(top, Files())("") == NO_DOC
        assert "about.md" in caplog.text
        assert Docs(top, Files(), encodings=("latin-1",))("").text == "café"

    def test_a_pipe_is_no_doc(self, tmp_path: Path) -> None:
        (tmp_path / ".ish").mkdir()
        os.mkfifo(tmp_path / ".ish/about.md")

        assert Docs(tmp_path, Files())("") == NO_DOC

    def test_a_large_file_is_read_in_part(self, tmp_path: Path) -> None:
        line = "æøå " * 10 + "\n"
        top = write(tmp_path, {".ish/about.md": line * (MAX_DOC_BYTES // 20)})

        doc = Docs(top, Files())("")

        assert doc.cut
        assert doc.text.splitlines()[-1] == line.strip()
        # A text of wide characters ends inside the bound of the bytes.
        for wide in ("\U0001f680", "\u4e2d"):
            (top / ".ish/about.md").write_text(wide * MAX_DOC_BYTES)
            assert Docs(top, Files())("") == doc_from(wide * MAX_DOC_CHARS, cut=True)


def reader(**docs: str):
    """Return what reads each of *docs* by its name, ``_`` for the whole tree."""
    texts = {name.replace("__", "/"): text for name, text in docs.items()}
    return lambda name: doc_from(texts.get(name or "_", ""))


def source(name: str, chunks: int, about: str = "") -> Part:
    return Part(name, chunks, about, (), f"/{name}")


def folder(name: str, chunks: int) -> Part:
    return Part(f"{name}/", chunks, under=f"/{name}")


DOCS = reader(
    _="# Tree\n\nThe product.\n\nAll of it.",
    docs="# Docs\n\nThe specifications.\n\nMore.",
    board=BOARD,
    board__SYS="# SYS\n\nThe system board.\n\nMore.",
)


class TestWhatACallShows:
    WHOLE = Contents(
        about="The sentence.",
        sources=(
            source("docs", 5, "Sentence of docs."),
            source("board/SYS", 3),
            source("board/HW", 2, "Sentence of the hardware."),
        ),
        folders=(folder("src", 4),),
        other=1,
    )

    def test_no_filter_reads_the_doc_of_the_tree(self) -> None:
        about = describe(self.WHOLE, DOCS)

        assert about.doc.text.endswith("All of it.")
        assert about.of == ""
        assert about.held.about == "The product."
        assert [p.about for p in about.held.sources] == [
            "The specifications.",
            "The system board.",
            "Sentence of the hardware.",
        ]
        assert about.groups == (
            Part("board/", 5, "Each board of the product.", (), "/board"),
        )
        assert about.for_answer().about == "The product."

    def test_a_filter_that_two_parts_pass_reads_no_whole_doc(self) -> None:
        held = Contents(
            sources=(source("docs", 1), source("board/SYS", 1)), narrowed=True
        )

        about = describe(held, DOCS)

        assert not about.doc
        assert about.held.about == "The product."

    def test_a_filter_that_one_part_passes_reads_its_doc(self) -> None:
        held = Contents(sources=(source("board/SYS", 1),), narrowed=True)

        about = describe(held, DOCS)

        assert about.of == "board/SYS"
        assert about.doc.text.startswith("# SYS")
        assert about.held.about == "The product."
        # The row of the part says what the part is.
        assert about.for_answer().about == "The product."

    def test_a_filter_that_one_group_passes_reads_the_doc_of_the_group(self) -> None:
        held = Contents(
            sources=(source("board/SYS", 1), source("board/HW", 1)), narrowed=True
        )

        about = describe(held, DOCS)

        assert about.of == "board"
        assert about.doc.text == BOARD.strip()
        assert about.held.about == "The product."
        assert about.for_answer().about == "Each board of the product."

    def test_a_part_with_no_doc_gives_the_doc_of_its_group(self) -> None:
        held = Contents(sources=(source("board/HW", 1),), narrowed=True)

        assert describe(held, DOCS).of == "board"

    @pytest.mark.parametrize(
        "held",
        [
            Contents(sources=(source("docs", 1),), other=1, narrowed=True),
            Contents(folders=(folder("src", 1),), narrowed=True),
            Contents(narrowed=True),
        ],
    )
    def test_a_filter_with_no_doc_to_choose_gives_the_summary(
        self, held: Contents
    ) -> None:
        about = describe(held, DOCS)

        assert not about.doc
        assert about.of == ""
        assert about.held.about == "The product."

    def test_a_name_reads_its_doc_whatever_passes(self) -> None:
        held = Contents(
            about="Sentence.",
            sources=(source("board/SYS", 1),),
            root="/board",
            narrowed=True,
        )

        about = describe(held, DOCS, name="board")

        assert about.of == about.name == "board"
        assert about.doc.text == BOARD.strip()
        assert about.held.about == "Each board of the product."
        assert about.groups == ()

    def test_a_place_that_was_opened_is_the_whole(self) -> None:
        held = Contents(folders=(folder("docs/boot", 1),), root="/docs", narrowed=True)

        about = describe(held, DOCS)

        # The place itself is no part of the place.
        assert about.held.about == "The specifications."
        assert not about.doc
        assert describe(Contents(root="/docs"), DOCS).doc.text.startswith("# Docs")

    def test_a_doc_with_no_summary_leaves_the_sentence(self) -> None:
        about = describe(self.WHOLE, reader(_="# Tree\n\n## Parts\n\nx"))

        assert about.held.about == "The sentence."
        assert about.doc.text.startswith("# Tree")

    def test_only_the_folders_that_a_table_names_are_read(self) -> None:
        asked: list[str] = []

        def read(name: str):
            asked.append(name)
            return NO_DOC

        many = tuple(folder(f"f{n}", 1) for n in range(100))
        about = describe(Contents(folders=many), read)

        assert len(asked) == MAX_FOLDERS + 1
        assert len(about.held.folders) == MAX_FOLDERS
        assert about.held.more == (100 - MAX_FOLDERS, 100 - MAX_FOLDERS)


class TestAnUnknownPart:
    def test_the_message_names_each_part(self) -> None:
        about = describe(TestWhatACallShows.WHOLE, DOCS)

        assert str(no_part("dcos\x1b[2J", about)) == (
            "There is no part `dcos\N{REPLACEMENT CHARACTER}[2J` here. The parts are: "
            "`board/`, `docs`, `board/SYS`, `board/HW`, `src/`."
        )

    def test_a_long_list_is_counted(self) -> None:
        many = tuple(source(f"s{n}", 1) for n in range(MAX_NAMES + 2))
        folders = tuple(folder(f"f{n}", 1) for n in range(MAX_FOLDERS + 5))
        about = describe(Contents(sources=many, folders=folders), DOCS)

        said = str(no_part("x", about))

        assert said.endswith(f"`s{MAX_NAMES - 1}`, and {2 + MAX_FOLDERS + 5} more.")

    def test_a_tree_with_no_part_says_so(self) -> None:
        about = describe(Contents(other=1), DOCS)

        assert str(no_part("x", about)) == (
            "There is no part `x` here. This tree names no part."
        )
