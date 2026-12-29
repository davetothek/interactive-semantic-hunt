"""Test the docs of a tree: which file each part reads, and what a call shows."""

import os
import time
from pathlib import Path

import pytest

from ish.application.about import (
    MAX_DOC_BYTES,
    MAX_DOC_CHARS,
    MAX_NAMES,
    MAX_NESTED,
    MAX_STEPS,
    MAX_SUMMARY_CHARS,
    NO_DOC,
    Docs,
    can_name,
    describe,
    doc_from,
    no_part,
    part_name,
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


class TestTheNameOfAPart:
    @pytest.mark.parametrize(
        ("typed", "name"),
        [
            ("src", "src"),
            (" ./src ", "src"),
            ("src/.", "src"),
            ("src//gen/./boot", "src/gen/boot"),
            ("/src", "src"),
            # A slash at the end names a folder.
            ("src/", "src/"),
            ("./src//", "src/"),
            (".", ""),
            ("./", ""),
            ("/", ""),
            ("", ""),
            # A name that leads out stays, and names no part.
            ("../src", "../src"),
        ],
    )
    def test_a_path_as_a_person_types_it_names_the_part(
        self, typed: str, name: str
    ) -> None:
        assert part_name(typed) == name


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
            ("- ```\n  make\n  ```\n\nWords.\n", "Words."),
            # The words of an item go on below its block, and describe the item.
            ("# Title\n\n1. Do:\n\n   ```\n   x\n   ```\n\n   Then wait.\n", ""),
            ("# Title\n\n- a\n\n  b\n\n  Title\n  -----\n\nWords.\n", "Words."),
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
            ("<1@a.example>", "‹1@a.example›"),
            # A character reference is the character it names, written as a word.
            ("&#91;1&#93; &lbrack;1&#x5d;", "(1) (1)"),
            ("R&amp;D writes &lt;name&gt; in 5&nbsp;V", "R&D writes ‹name› in 5\xa0V"),
            # Four spaces at the start of a line are the indent of code.
            ("a\n\n&nbsp;&nbsp;&nbsp;&#32;b", "a\n\n\xa0\xa0\xa0\xa0b"),
            ("&amp;#91;1&amp;#93;", "＆#91;1＆#93;"),
            ("a&#10;&#96;&#96;&#96;&#x202e;&#0;b&none;", "a\xa0'''\ufffdb＆none;"),
            ("&#42;a&#42; &#124; &#92;`b`", "\\*a\\* │ \\\\ `b`"),
            ("a &equals; b &#126; c &#43; d &gt; e", "a = b ~ c + d > e"),
            ("&gt; 5\n- &#35; x &#35;", "\\> 5\n- \\# x #"),
            # A page tool reads what stands between two such lines as data.
            ("---\n[a](b)\n---\n\n---", "***\na (b)\n---\n\n---"),
            ("---- x", "\\---- x"),
            ("R&D, a & b; &c", "R&D, a & b; &c"),
            # A code span that a view can read in another way is words.
            ("a ` b [1]", "a ' b (1)"),
            ("a \\`[1]` b", "a \\'(1)' b"),
            # A span that goes on past a line end is on one line.
            ("Run `make\n  -j[1]` [1] `end`.", "Run `make -j[1]` (1) `end`."),
            ("a `b |\nc`\nd", "a `b | c`\nd"),
            ("- a `b\n  <c>`, `d\n      | e`", "- a `b <c>`, `d | e`"),
            ("a `b\n> c` `d\n***\ne`", "a 'b\n> c' 'd\n***\ne'"),
            ("- a ` b\n- c ` d", "- a ' b\n- c ' d"),
            ("# a `b\nc` d", "# a 'b\nc' d"),
            ("a|`b\n-|-\nc`|d", "a|'b\n-|-\nc'|d"),
            ("a `` ` `` and ```b[1]```", "a `` ` `` and `b[1]`"),
            ("[](\\)`[1]`", "\\ `[1]`"),
            ("https://a.example/`b`", "https://a.example/ `b`"),
            ("https://a.example/ `b`", "https://a.example/ `b`"),
            # A row of a table ends a cell at each bar, also in code.
            ("`a|b` c", "`a|b` c"),
            ("|a|\n|-|\n|`b|[1]\\|c`|", "|a|\n|-|\n|`b\\|[1]\\|c`|"),
            ("`a|b`\n- |c|\n  |-|\n  |`d|e`|", "`a|b`\n- |c|\n  |-|\n  |`d\\|e`|"),
            # A line under words with no such cells is the rule of no table.
            ("Usage\n-----\nRun `a | b`.", "Usage\n-----\nRun `a | b`."),
            ("`a | b`\n---", "`a | b`\n---"),
            ("Run `a | b`:\n- 10", "Run `a | b`:\n- 10"),
            # A fence that no block of code has is words.
            ("a ~~~ ```", "a ~ '''"),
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
            ("```\na[1]\n```\n[1]", "```\na[1]\n```\n\n(1)"),
            ("a\n```c\nint a[1];", "a\n\n```c\nint a[1];\n```"),
            ("~~~~ python x\n```\nb", "````python\n```\nb\n````"),
            ("```\n\ta\n\n  b\n```", "```\n\ta\n\n  b\n```"),
            ("```<b>&#91;\n```", "```\n```"),
            # A block in an item of a list stays in it, on lines of its own.
            ("1. a\n\n   ```\n   b\n     c", "1. a\n\n   ```\n   b\n     c\n   ```"),
            (
                "1. ```\n   make\n   ```\n2. Next [1].",
                "1. \xa0\n\n   ```\n   make\n   ```\n\n2. Next (1).",
            ),
            (
                "- a\n\n  - ```\n    b\n\n    c\n- d",
                "- a\n\n  - \xa0\n\n    ```\n    b\n\n    c\n    ```\n\n- d",
            ),
            (
                "- a\n- 10.  ```\n       b",
                "- a\n\n- \xa0\n\n  10.  \xa0\n\n       ```\n       b\n       ```",
            ),
            # The line of the mark holds nothing else, and the block is below it.
            ("a\n-\n  ```\n  b\n- c", "a\n\n- \xa0\n\n  ```\n  b\n  ```\n\n- c"),
            (
                "-\n  1. ```\n     b",
                "- \xa0\n\n  1. \xa0\n\n     ```\n     b\n     ```",
            ),
            ("-\n- ```\n  b", "-\n\n- \xa0\n\n  ```\n  b\n  ```"),
            ("> -\n>   ```\n>   b", "> -\n\n```\nb\n```"),
            ("-     ```\n-\n  ```\n  b", "-     '''\n\n- \xa0\n\n  ```\n  b\n  ```"),
            # A tab in a block is one, also when the item takes a part of it.
            ("- ```\n  a:\n  \tb\n\tc", "- \xa0\n\n  ```\n  a:\n  \tb\n    c\n  ```"),
            # What goes on below the block keeps its place in the lists.
            (
                "- a\n    - b\n\n        ```\n        c\n        ```\n\n    - d\n- e",
                "- a\n    - b\n\n      ```\n      c\n      ```\n\n    - d\n- e",
            ),
            # A quote ends its own block.
            ("> ```\n> b[1]\nc", "```\nb[1]\n```\n\nc"),
            ("> ```\n> b\n\n```", "```\nb\n```\n\n```\n```"),
            # Four spaces are too many for a fence, at its start and at its end.
            ("a\n\n    ```\n[1]", "a\n\n    '''\n(1)"),
            ("```\nmake\n    ```\n", "````\nmake\n    ```\n````"),
            ("``` a`b\n[1]", "''' a'b\n(1)"),
        ],
    )
    def test_each_block_of_code_is_written_in_one_form(
        self, text: str, seen: str
    ) -> None:
        assert shown(doc_from(text).text) == seen

    def test_a_block_in_too_many_quotes_is_words(self) -> None:
        quotes = "> " * MAX_NESTED

        assert shown(f"{quotes}```\n[1]") == "```\n```\n\n(1)"
        assert shown(f"{quotes}> ```\n[1]") == f"{quotes}> '''\n(1)"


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

    @pytest.mark.parametrize("name", ["a/" * 16_000 + "a", "a" * 32_000])
    def test_a_name_that_no_part_can_have_makes_no_path(
        self, tmp_path: Path, monkeypatch, name: str
    ) -> None:
        looked: list[object] = []
        monkeypatch.setattr(os.path, "isfile", lambda path: bool(looked.append(path)))
        monkeypatch.setattr(Docs, "_spot", lambda *_of: looked.append("a path"))

        assert Docs(tmp_path, Files())(name) == NO_DOC
        assert not can_name(name)
        assert looked == []

    def test_the_longest_name_looks_at_a_few_files(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        name = "/".join(["a"] * MAX_STEPS)
        looked: list[object] = []
        monkeypatch.setattr(os.path, "isfile", lambda path: bool(looked.append(path)))

        assert can_name(name)
        assert Docs(tmp_path, Files())(name) == NO_DOC
        # One in each directory above the part, and two of the part itself.
        assert 0 < len(looked) <= MAX_STEPS + len(tmp_path.parents) + 2

    def test_a_folder_with_the_name_of_a_source_has_its_own_doc(
        self, tmp_path: Path
    ) -> None:
        specs = write(tmp_path / "specs", {".ish/about.md": "The source."})
        top = write(tmp_path / "repo", {"docs/.ish/about.md": "The plans."})
        files = Files(base=tmp_path / "names", places={specs: "docs"})
        read = self.docs(top, files=files, sources=("docs",))

        assert read("docs").text == "The source."
        assert read("docs/").text == "The plans."
        # The file with the name of the source describes the source.
        write(top, {".ish/about/docs.md": "The source, from here."})
        write(top, {".ish/about/src.md": "The code."})
        read = self.docs(top, files=files, sources=("docs",))
        assert read("docs").text == "The source, from here."
        assert read("docs/").text == "The plans."
        assert read("src/").text == read("src").text == "The code."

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

    def test_a_folder_that_is_a_link_out_of_the_tree_has_no_doc(
        self, tmp_path: Path, caplog
    ) -> None:
        write(
            tmp_path / "out",
            {".ish/about.md": "secret", ".ish/about/x.md": "secret", "x/a.md": "a"},
        )
        top = write(tmp_path / "repo", {"src/.ish/about.md": "The code."})
        (top / "linked").symlink_to(tmp_path / "out")
        (top / "same").symlink_to(top / "src")
        read = Docs(top, Files())

        assert read("linked") == read("linked/x") == NO_DOC
        assert str(top / "linked/.ish/about.md") in caplog.text
        # A link that stays in the tree is a folder of the tree.
        assert read("same").text == "The code."
        # A person who opens the link opens the tree that it leads to.
        assert Docs(top / "linked", Files())("").text == "secret"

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
        # A line end of UTF-16 takes two bytes, and the bound can split it.
        for codec in ("utf-16-le", "utf-16-be", "utf-32"):
            mark = "" if codec == "utf-32" else "\ufeff"
            wide = (mark + line * (MAX_DOC_BYTES // 40)).encode(codec)
            (top / ".ish/about.md").write_bytes(wide)
            doc = Docs(top, Files())("")
            assert doc.cut
            assert doc.text.splitlines()[-1] == line.strip()
            assert len(doc.text) > MAX_DOC_CHARS - 2 * len(line)
        # A text of wide characters ends inside the bound of the bytes.
        for wide in ("\U0001f680", "\u4e2d"):
            (top / ".ish/about.md").write_text(wide * MAX_DOC_BYTES)
            assert Docs(top, Files())("") == doc_from(wide * MAX_DOC_CHARS, cut=True)


def reader(**docs: str):
    """Return what reads each of *docs* by its name, ``_`` for the whole tree."""
    texts = {name.replace("__", "/"): text for name, text in docs.items()}
    return lambda name: doc_from(texts.get(name.rstrip("/") or "_", ""))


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

    def test_a_folder_with_the_name_of_a_source_reads_its_directory(self) -> None:
        docs = {"docs": "The source.", "docs/": "The plans."}
        both = Contents(sources=(source("docs", 2),), folders=(folder("docs", 1),))
        held = Contents(folders=(folder("docs", 1),), narrowed=True)

        def read(name: str):
            return doc_from(docs.get(name, ""))

        about = describe(both, read)
        assert about.held.sources[0].about == "The source."
        assert about.held.folders[0].about == "The plans."
        # A filter that passes the folder alone shows the doc of the folder.
        about = describe(held, read)
        assert (about.of, about.doc.text) == ("docs", "The plans.")
        about = describe(Contents(root="/docs"), read, name="docs/")
        assert (about.of, about.doc.text) == ("docs/", "The plans.")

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
