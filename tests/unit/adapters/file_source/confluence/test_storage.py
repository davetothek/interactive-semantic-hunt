"""Test the Markdown that ish makes from the storage format of a page."""

import gc
import re
import sys
import time
import tracemalloc
from pathlib import Path

import pytest

from ish.adapters.file_source.confluence import _storage
from ish.adapters.file_source.confluence._storage import CONVERTER, markdown
from ish.adapters.parser.markdown import markdown_parser
from ish.domain.chunk import Chunk
from ish.domain.text import decode, fences
from tests.unit.adapters.file_source.mutations import mutations

ADDRESS = "https://wiki.example.com/pages/viewpage.action?pageId=12345"


def body(storage: str) -> str:
    """Return the Markdown of *storage* with no title and no last newline."""
    text = markdown("Handbook", storage, ADDRESS)
    assert text.startswith("# Handbook\n")
    assert text.endswith("\n")
    return text.removeprefix("# Handbook\n").removeprefix("\n").removesuffix("\n")


def sections(text: str) -> list[Chunk]:
    """Return the chunks that ish makes from *text* once it is a file."""
    path = Path("Handbook (12345).md")
    return list(markdown_parser().parse(path, decode(text.encode())))


def names(text: str) -> list[str | None]:
    """Return the name of each chunk of *text*."""
    return [chunk.symbol for chunk in sections(text)]


def macro(name: str, inside: str = "", /, **parameters: str) -> str:
    """Return the storage format of the macro *name*."""
    values = "".join(
        f'<ac:parameter ac:name="{key}">{value}</ac:parameter>'
        for key, value in parameters.items()
    )
    return (
        f'<ac:structured-macro ac:name="{name}" ac:schema-version="1">'
        f"{values}{inside}</ac:structured-macro>"
    )


def plain(text: str) -> str:
    """Return *text* as the body of a macro that holds no markup."""
    return f"<ac:plain-text-body><![CDATA[{text}]]></ac:plain-text-body>"


def rich(storage: str) -> str:
    """Return *storage* as the body of a macro that holds markup."""
    return f"<ac:rich-text-body>{storage}</ac:rich-text-body>"


def link(inside: str, text: str | None = None) -> str:
    """Return a link to the resource *inside*."""
    shown = (
        ""
        if text is None
        else (f"<ac:plain-text-link-body><![CDATA[{text}]]></ac:plain-text-link-body>")
    )
    return f"<ac:link>{inside}{shown}</ac:link>"


def table(*rows: str) -> str:
    """Return a table of *rows*, each the markup of its cells."""
    return (
        "<table><tbody>" + "".join(f"<tr>{r}</tr>" for r in rows) + "</tbody></table>"
    )


class TestTitle:
    """Verify the title of the page is the first heading of its text."""

    def test_the_title_is_line_one(self) -> None:
        text = markdown("Flash: the A/B board", "<p>One.</p>", ADDRESS)
        assert text == "# Flash: the A/B board\n\nOne.\n"

    def test_a_title_takes_one_line(self) -> None:
        assert markdown(" A\n# B\u200b ", "", ADDRESS) == "# A # B\n"

    @pytest.mark.parametrize("title", ["", " ", "\u200b"])
    def test_a_page_with_no_title_still_has_a_heading(self, title) -> None:
        text = markdown(title, "<p>One.</p>", ADDRESS)
        assert names(text) == ["no title"]

    def test_a_long_title_is_cut(self) -> None:
        text = markdown("a" * 5_000, "", ADDRESS)
        assert text == f"# {'a' * _storage.MAX_TITLE}\n"

    def test_the_converter_has_a_number(self) -> None:
        assert isinstance(CONVERTER, int)


class TestText:
    """Verify a paragraph is one line, and each of its words stays."""

    def test_a_paragraph_is_one_line(self) -> None:
        assert body("<p>One\n  two<br/>three&nbsp;four</p>") == "One two three four"

    def test_paragraphs_stand_apart(self) -> None:
        assert body("<p>One</p><p> </p><p>Two</p>tail") == "One\n\nTwo\n\ntail"

    def test_a_line_break_that_a_word_processor_leaves_divides_words(self) -> None:
        assert body("<p>one\x0btwo\x0cthree</p>") == "one two three"

    def test_bold_and_struck_text(self) -> None:
        storage = "<p>a<strong> b </strong>c <b>d</b> <s>e</s> <del>f</del></p>"
        assert body(storage) == "a **b** c **d** ~~e~~ ~~f~~"

    def test_bold_inside_bold_marks_once(self) -> None:
        assert body("<p><strong>a <b>b</b></strong></p>") == "**a b**"

    def test_bold_with_no_text_marks_nothing(self) -> None:
        assert body("<p>a<strong> </strong>b<strong></strong></p>") == "a b"

    def test_bold_around_paragraphs_marks_each(self) -> None:
        storage = "<strong>a<p>b</p></strong>c"
        assert body(storage) == "**a**\n\n**b**\n\nc"

    def test_a_power_is_no_other_number(self) -> None:
        storage = (
            "<p>10<sup>-6</sup>, 2<sup>n</sup>, 1<sup>st</sup>, H<sub>2</sub>O</p>"
        )
        assert body(storage) == "10^-6, 2^n, 1st, H2O"

    def test_inline_code(self) -> None:
        assert body("<p>Run <code>make  all</code>.</p>") == "Run `make all`."

    def test_inline_code_marks_nothing_inside(self) -> None:
        assert body("<p><code>a <strong>b</strong></code></p>") == "`a b`"

    def test_inline_code_with_no_text(self) -> None:
        assert body("<p>a <code></code>b</p>") == "a b"

    def test_inline_code_that_holds_backticks(self) -> None:
        assert body("<p>x <code>`a`</code></p>") == "x `` `a` ``"
        assert body("<p>x <code>a``b</code></p>") == "x `a``b`"

    def test_a_date_an_emoticon_and_a_hint(self) -> None:
        storage = (
            '<p><time datetime="2026-01-02"></time> <ac:emoticon ac:name="tick"/>'
            "<ac:placeholder>Type a <strong>name</strong>.</ac:placeholder>"
            "<ac:emoticon/></p>"
        )
        assert body(storage) == "2026-01-02 (tick)"

    def test_a_comment_mark_keeps_its_text(self) -> None:
        storage = (
            '<p>a <ac:inline-comment-marker ac:ref="1">b</ac:inline-comment-marker></p>'
        )
        assert body(storage) == "a b"

    def test_an_unknown_element_keeps_its_text(self) -> None:
        assert body("<p>a <x:new>b</x:new> <!-- c --><?d e?></p>") == "a b"

    def test_no_character_without_a_width_stays(self) -> None:
        storage = "<p>\ufeffa\u200bb\u2060c&#8203;d&zwnj;e&#xFEFF;\u00adf</p>"
        assert body(storage) == "abcdef"

    def test_no_control_character_stays(self) -> None:
        assert body("<p>a\x00\x1b[1mb\ufffe</p>") == "a[1mb"

    def test_half_a_character_becomes_a_mark(self) -> None:
        assert body("<p>a\ud83d b \ud83d\ude80</p>") == "a\ufffd b \U0001f680"

    def test_entities(self) -> None:
        storage = "<p>&lt;b&gt; &amp;amp; &eacute; &check; &nosuch; &amp;lt;</p>"
        assert body(storage) == "<b> &amp; é \u2713 &nosuch; &lt;"

    def test_an_entity_in_an_attribute(self) -> None:
        storage = '<ac:image ac:alt="A&nbsp;&eacute;&#8203;"/>'
        assert body(storage) == "[image: A é]"


class TestLinesThatReadAsMarkup:
    """Verify no text of a page opens a section or a block of code."""

    @pytest.mark.parametrize("line", ["# a", "### a", "``` a", "~~~~", "#"])
    def test_a_backslash_stands_before_the_line(self, line) -> None:
        text = f"<p>{line}</p><h1>Next</h1>"
        assert body(text) == f"\\{line}\n\n## Next"
        assert names(markdown("Handbook", text, ADDRESS)) == [
            "Handbook",
            "Handbook > Next",
        ]

    @pytest.mark.parametrize("line", ["#define A", "`a` b", "~~a~~"])
    def test_another_line_stays_as_it_is(self, line) -> None:
        assert body(f"<p>{line}</p>") == line

    def test_a_code_span_that_reads_as_a_fence(self) -> None:
        storage = "<p><code>a`b``c</code></p><h1>Next</h1>"
        assert body(storage).startswith("\\```a`b``c```")
        assert len(names(markdown("Handbook", storage, ADDRESS))) == 2


class TestHeadings:
    """Verify each heading of a page becomes a section of its file."""

    def test_a_heading_moves_down_one_level(self) -> None:
        storage = "".join(f"<h{n}>H{n}</h{n}>" for n in range(1, 7))
        assert body(storage).split("\n\n") == [
            "## H1",
            "### H2",
            "#### H3",
            "##### H4",
            "###### H5",
            "###### H6",
        ]

    def test_each_heading_is_a_section(self) -> None:
        storage = "<p>Intro</p><h1>Install</h1><p>a</p><h2>Linux</h2><h1>Use</h1>"
        assert names(markdown("Handbook", storage, ADDRESS)) == [
            "Handbook",
            "Handbook > Install",
            "Handbook > Install > Linux",
            "Handbook > Use",
        ]

    def test_a_heading_is_plain_text(self) -> None:
        storage = (
            f"<h1>{macro('anchor')}<strong>Set</strong><br/><code>A</code></h1>"
            "<strong><h2>B</h2></strong>"
        )
        assert body(storage) == "## Set `A`\n\n### B"

    def test_a_heading_with_no_text_is_no_section(self) -> None:
        assert body("<h1><br/></h1><p>a</p>") == "a"

    def test_a_heading_in_a_list_is_a_section_with_its_number(self) -> None:
        storage = (
            "<ol><li><h1>Install</h1><p>a</p></li><li><h1>Use</h1></li></ol>"
            "<ul><li><h1>End</h1></li></ul>"
        )
        assert body(storage) == ("## 1. Install\n\n   a\n\n## 2. Use\n\n## End")

    def test_a_heading_in_a_macro_or_a_layout_is_a_section(self) -> None:
        inside = rich("<h2>In</h2><p>a</p>")
        storage = (
            "<ac:layout><ac:layout-section><ac:layout-cell><h1>Top</h1>"
            f"{macro('info', inside)}</ac:layout-cell></ac:layout-section></ac:layout>"
        )
        assert names(markdown("Handbook", storage, ADDRESS)) == [
            "Handbook",
            "Handbook > Top",
            "Handbook > Top > In",
        ]

    def test_a_heading_in_a_cell_stays_in_its_table(self) -> None:
        storage = table("<th><h1>Name</h1></th>", "<td><h2>a</h2>b</td>")
        assert body(storage) == "| Name |\n|---|\n| a b |"


class TestLists:
    """Verify a list keeps its order and its levels."""

    def test_nested_lists(self) -> None:
        storage = (
            "<p>Do:</p><ol><li>one<ul><li>a</li><li><p>b</p><p>c</p></li></ul></li>"
            "<li>two</li></ol><p>End</p>"
        )
        assert body(storage) == (
            "Do:\n\n1. one\n   - a\n   - b\n\n     c\n2. two\n\nEnd"
        )

    def test_an_ordered_list_can_start_later(self) -> None:
        assert body('<ol start="9"><li>a</li><li>b</li></ol>') == "9. a\n10. b"

    def test_an_item_with_only_a_list(self) -> None:
        assert body("<ul><li><ul><li>a</li></ul></li></ul>") == "- - a"

    def test_an_empty_item_leaves_no_line(self) -> None:
        assert body("<ul><li>a</li><li> </li></ul><p>b</p>") == "- a\n\nb"

    def test_an_item_with_no_list(self) -> None:
        assert body("<li>a</li>") == "- a"

    def test_a_task_list(self) -> None:
        def task(status: str, text: str) -> str:
            return (
                f"<ac:task><ac:task-id>7</ac:task-id><ac:task-uuid>u</ac:task-uuid>"
                f"<ac:task-status>{status}</ac:task-status>"
                f"<ac:task-body><span>{text}</span></ac:task-body></ac:task>"
            )

        nested = f"b<ac:task-list>{task('complete', 'c')}</ac:task-list>"
        storage = (
            f"<ac:task-list>\n{task('complete', 'a')}\n{task('incomplete', nested)}\n"
            "</ac:task-list>"
        )
        assert body(storage) == "- [x] a\n- [ ] b\n  - [x] c"
        assert body(table(f"<td>{storage}</td>")) == ("| [x] a; [ ] b [x] c |\n|---|")

    def test_code_in_an_item_keeps_its_fence(self) -> None:
        code = macro("code", plain("# a\n\nb"), language="c")
        storage = f"<ol><li>x{code}</li><li>{code}</li></ol><h1>Next</h1>"
        text = markdown("Handbook", storage, ADDRESS)
        assert "1. x\n\n   ```c\n   # a\n   \n   b\n   ```\n2.\n   ```c\n" in text
        assert names(text) == ["Handbook", "Handbook > Next"]

    def test_a_quote(self) -> None:
        storage = "<blockquote><p>a</p><ul><li>b</li></ul></blockquote><p>c</p>"
        assert body(storage) == "> a\n\n> - b\n\nc"
        assert body(table(f"<td>{storage}</td>")) == "| a b; c |\n|---|"


class TestCode:
    """Verify code stays as it is, inside its fence."""

    def test_code_with_a_title_and_a_language(self) -> None:
        storage = macro(
            "code", plain("int a;\n\n  # b &amp;\n"), language="c", title="A <b>x</b>"
        )
        assert body(storage) == "**A x**\n\n```c\nint a;\n\n  # b &amp;\n```"

    def test_code_with_the_end_of_a_section_of_text(self) -> None:
        storage = macro("code", plain("a[b[0]]]]><![CDATA[>c"))
        assert body(storage) == "```\na[b[0]]>c\n```"

    def test_code_after_its_parameters_or_before(self) -> None:
        parameter = '<ac:parameter ac:name="language">c</ac:parameter>'
        storage = f'<ac:macro ac:name="code">{plain("a")}{parameter}</ac:macro>'
        assert body(storage) == "```c\na\n```"

    @pytest.mark.parametrize("language", ["none", "", "a b", "c`", "x\n# y", "c" * 99])
    def test_a_language_that_is_no_name_is_left_out(self, language) -> None:
        assert body(macro("code", plain("a"), language=language)) == "```\na\n```"

    @pytest.mark.parametrize("language", ["c++", "c#", "html/xml", "objective-c"])
    def test_a_language_with_a_sign(self, language) -> None:
        storage = macro("code", plain("a"), language=language)
        assert body(storage) == f"```{language}\na\n```"

    def test_code_with_no_text(self) -> None:
        assert body(macro("code", plain(" \n"), title="A")) == "**A**"
        assert body(macro("code")) == ""

    def test_code_that_holds_one_fence_gets_the_other(self) -> None:
        code = "a\n  ```c\n# b\n```"
        storage = macro("noformat", plain(code)) + "<h1>Next</h1>"
        text = markdown("Handbook", storage, ADDRESS)
        assert f"~~~\n{code}\n~~~" in text
        assert names(text) == ["Handbook", "Handbook > Next"]

    def test_code_that_holds_both_fences(self) -> None:
        code = "~~~\n# a\n\u3000```\n# b\n```c"
        storage = macro("code", plain(code)) + "<h1>Next</h1>"
        text = markdown("Handbook", storage, ADDRESS)
        assert "```\n~~~\n# a\n\u3000\\```\n# b\n\\```c\n```" in text
        assert names(text) == ["Handbook", "Handbook > Next"]
        assert len(fences(text)) == 1

    @pytest.mark.parametrize("end", ["\r", "\r\n", "&#13;", "&#13;\n"])
    def test_each_line_end_is_one_newline(self, end) -> None:
        storage = f"<pre>a{end}``` b</pre><h1>Next</h1>"
        text = markdown("Handbook", storage, ADDRESS)
        assert "~~~\na\n``` b\n~~~" in text
        assert len(names(text)) == 2

    def test_text_that_keeps_its_lines(self) -> None:
        storage = (
            "<pre>a<br/><span>  b</span> <strong>c</strong>"
            f"{macro('status', title='d')}<ac:placeholder>e</ac:placeholder></pre>"
        )
        assert body(storage) == "```\na\n  b c\n```"

    def test_code_in_a_cell_stays_in_its_row(self) -> None:
        code = macro("code", plain("a | b\n\n  `c`"), title="T", language="c")
        assert body(table(f"<td>x{code}y</td>")) == (
            "| x **T** `a \\| b` `` `c` `` y |\n|---|"
        )


class TestTables:
    """Verify a table is one table of one line for each row."""

    def test_a_table(self) -> None:
        storage = (
            "<table><colgroup><col/><col/></colgroup><tbody>\n"
            "<tr><th>Name</th><th>Value</th></tr>\n"
            "<tr><td><p>a|b</p><p>c</p></td><td>1<br/>2</td></tr></tbody></table>"
        )
        assert body(storage) == ("| Name | Value |\n|---|---|\n| a\\|b c | 1 2 |")

    def test_a_cell_over_rows_repeats_its_text(self) -> None:
        storage = table(
            "<th>A</th><th>B</th><th>C</th>",
            '<td>1</td><td rowspan="3">x</td><td>2</td>',
            "<td>3</td><td>4</td>",
            "<td>5</td>",
            "<td>6</td><td>7</td>",
        )
        assert body(storage).splitlines()[2:] == [
            "| 1 | x | 2 |",
            "| 3 | x | 4 |",
            "| 5 | x |",
            "| 6 | 7 |",
        ]

    def test_a_cell_over_columns_leaves_blanks(self) -> None:
        storage = table(
            '<th colspan="2">A</th><th>B</th>',
            "<td>1</td><td>2</td><td>3</td>",
            '<td colspan="3">4</td>',
        )
        assert body(storage).splitlines() == [
            "| A |  | B |",
            "|---|---|---|",
            "| 1 | 2 | 3 |",
            "| 4 |  |  |",
        ]

    def test_a_cell_over_rows_and_columns(self) -> None:
        storage = table(
            '<td colspan="2" rowspan="2">a</td><td>b</td>',
            "<td>c</td>",
            '<td>d</td><td rowspan="2">e</td><td>f</td>',
            '<td colspan="2">g</td>',
            "<td>h</td><td>i</td>",
        )
        assert body(storage).splitlines() == [
            "| a |  | b |",
            "|---|---|---|",
            "| a |  | c |",
            "| d | e | f |",
            "| g |  |",
            "| h | i |",
        ]

    def test_a_span_after_a_short_row(self) -> None:
        storage = table(
            '<td>a</td><td>b</td><td rowspan="2">c</td>', "<td>d</td>", "<td>e</td>"
        )
        assert body(storage).splitlines()[2:] == ["| d |  | c |", "| e |"]

    def test_a_span_ends_with_its_part_of_the_table(self) -> None:
        storage = (
            '<table><thead><tr><th rowspan="9">a</th><th>b</th></tr></thead>'
            "<tbody><tr><td>c</td></tr></tbody></table>"
        )
        assert body(storage).splitlines()[2:] == ["| c |"]

    def test_a_wide_span_makes_no_empty_columns(self) -> None:
        storage = table('<td colspan="99999999999">a</td>', "<td>b</td><td>c</td>")
        assert body(storage) == "| a |  |\n|---|---|\n| b | c |"

    @pytest.mark.parametrize("span", ["0", "-1", "x", "", "\u00b2"])
    def test_a_span_that_is_no_number_is_one(self, span) -> None:
        storage = table(f'<td rowspan="{span}" colspan="{span}">a</td><td>b</td>')
        assert body(storage + "<p>c</p>") == "| a | b |\n|---|---|\n\nc"

    def test_rows_with_no_text_go_away(self) -> None:
        storage = table("<td> </td>", "<td>a</td>", "<td></td>", "", "<td>b</td>")
        assert body(storage) == "| a |\n|---|\n| b |"
        assert body(table("<td></td>")) == ""

    def test_lists_and_tables_in_a_cell_stay_on_its_line(self) -> None:
        inner = table("<td>1</td><td>2</td>", "<td>3</td>")
        items = "<ol><li>a<ul><li>b</li></ul></li><li><strong>c</strong></li></ol>"
        assert body(table(f"<td>{items}</td><td>{inner}x;</td>")) == (
            "| 1. a b; 2. **c** | 1 2; 3; x; |\n|---|---|"
        )

    def test_bold_around_a_list_in_a_cell(self) -> None:
        storage = table("<td><strong><ul><li>a</li></ul></strong>b</td>")
        assert body(storage) == "| **a**; b |\n|---|"

    def test_a_table_in_a_list_is_one_table(self) -> None:
        inner = table("<td>a</td>", "<td>b</td>")
        storage = f"<ul><li>{inner}</li><li>c{inner}</li></ul>"
        assert body(storage) == (
            "-\n  | a |\n  |---|\n  | b |\n- c\n\n  | a |\n  |---|\n  | b |"
        )

    def test_text_outside_a_cell_stays(self) -> None:
        storage = "<table><caption>T</caption><tr>x<td>a</td></tr><td>b</td></table>"
        assert body(storage) == "T\n\nx\n\n| a |\n|---|\n| b |"

    def test_parts_of_a_table_with_no_table_keep_their_text(self) -> None:
        assert body("<tr><td>a</td><td>b</td></tr>") == "a\n\nb"
        assert body("<tbody>a</tbody>") == "a"

    def test_a_table_right_inside_a_table_adds_its_rows(self) -> None:
        inner = table("<td>a</td>")
        assert body(f"<table>{inner}</table>") == "| a |\n|---|"

    def test_a_table_stays_one_table_in_one_section(self) -> None:
        code = macro("code", plain("# a\n```\n# b"))
        rows = (f"<td><h1>x{n}</h1>{code}<p># y</p></td>" for n in range(5))
        storage = f"<h1>T</h1>{table(*rows)}<h1>Next</h1>"
        found = sections(markdown("Handbook", storage, ADDRESS))
        assert [chunk.symbol for chunk in found] == [
            "Handbook",
            "Handbook > T",
            "Handbook > Next",
        ]
        lines = found[1].text.strip().splitlines()[2:]
        assert len(lines) == 6
        assert all(line.startswith("|") and line.endswith("|") for line in lines)


class TestLinks:
    """Verify a link shows its text and where it leads."""

    PAGE = '<ri:page ri:content-title="Setup" ri:space-key="DEMO"/>'

    def test_a_page(self) -> None:
        assert body(link(self.PAGE)) == "Setup"
        assert body(link(self.PAGE, "Setup")) == "Setup"
        assert body(link(self.PAGE, "read this")) == 'read this (page "Setup")'

    def test_a_page_with_no_title(self) -> None:
        assert body(link('<ri:page ri:space-key="DEMO"/>', "a")) == "a"
        assert body(link('<ri:content-entity ri:content-id="1"/>', "a")) == "a"

    def test_a_link_with_markup_in_its_text(self) -> None:
        storage = (
            f"<p>See<ac:link>{self.PAGE}<ac:link-body> <strong>a</strong> "
            '<ac:image><ri:attachment ri:filename="b.png"/></ac:image>'
            "</ac:link-body></ac:link>.</p>"
        )
        assert body(storage) == 'See **a** [image: b.png] (page "Setup").'

    def test_a_link_around_paragraphs(self) -> None:
        storage = f"<ac:link>{self.PAGE}<ac:link-body><p>a</p></ac:link-body></ac:link>"
        assert body(storage) == 'a (page "Setup")'

    def test_a_place_on_the_same_page(self) -> None:
        assert body('<ac:link ac:anchor="Use"/>') == "Use"
        assert body('<p><a href="#use">below</a></p>') == "below"

    def test_a_person_a_file_a_space_and_a_shortcut(self) -> None:
        user = '<ri:user ri:userkey="0123"/>'
        file = (
            '<ri:attachment ri:filename="a.pdf"><ri:page ri:content-title="B"/>'
            "</ri:attachment>"
        )
        shortcut = '<ri:shortcut ri:key="bug" ri:parameter="7"/>'
        assert body(link(user)) == "@user"
        assert body(link(user, "Ada")) == "Ada"
        assert body(link(file)) == "[file: a.pdf]"
        assert body(link(file, "a.pdf")) == "[file: a.pdf]"
        assert body(link(file, "the plan")) == "the plan [file: a.pdf]"
        assert body(link('<ri:space ri:space-key="DEMO"/>')) == "DEMO"
        assert body(link(shortcut)) == "7"
        assert body(link('<ri:url ri:value="https://a.example"/>', "a")) == (
            "[a](https://a.example)"
        )

    def test_a_web_address(self) -> None:
        def web(address: str, text: str) -> str:
            return body(f'<p><a href="{address}">{text}</a></p>')

        assert web("https://a.example/b", "the <em>b</em>") == (
            "[the b](https://a.example/b)"
        )
        assert web("https://a.example/", "https://a.example") == "https://a.example/"
        assert web("https://a.example/b", "") == "https://a.example/b"
        assert web("https://a.example/b_(c) d", "x") == (
            "[x](https://a.example/b_%28c%29%20d)"
        )
        assert web("mailto:help@example.com", "help@example.com") == "help@example.com"
        assert web("mailto:help@example.com", "Help") == (
            "[Help](mailto:help@example.com)"
        )
        assert web("https://[a", "x") == "[x](https://[a)"

    @pytest.mark.parametrize(
        "address", ["javascript:alert(1)", "javascript:open('https://a.example')"]
    )
    def test_an_address_that_no_browser_opens(self, address) -> None:
        assert body(f'<a href="{address}">x</a>') == "x"
        assert body(link(f'<ri:url ri:value="{address}"/>', "x")) == "x"

    def test_an_address_of_the_site_becomes_whole(self) -> None:
        storage = '<a href="/display/DEMO/Setup">a</a> <a href="?pageId=7">b</a>'
        assert body(storage) == (
            "[a](https://wiki.example.com/display/DEMO/Setup) "
            "[b](https://wiki.example.com/pages/viewpage.action?pageId=7)"
        )

    def test_a_long_address_of_the_site_becomes_whole(self) -> None:
        query = "jql=" + "a" * (_storage.MAX_JOINED - len("/issues/?jql="))
        assert body(f'<a href="/issues/?{query}">the bugs</a>') == (
            "[the bugs](https://wiki.example.com/issues/)"
        )

    def test_an_address_of_the_site_past_the_limit_leaves_its_text(self) -> None:
        address = "/login?to=https://a.example/" + "a" * _storage.MAX_JOINED
        assert body(f'<p>See <a href="{address}">the login</a>.</p>') == (
            "See the login."
        )

    def test_a_mark_that_leads_nowhere(self) -> None:
        assert body('<p><a name="x">a</a></p>') == "a"

    def test_a_link_inside_a_link_is_part_of_its_text(self) -> None:
        inner = link(self.PAGE, "b")
        assert body(f'<a href="https://a.example">a {inner}</a>') == (
            "[a b](https://a.example)"
        )

    def test_a_long_address_loses_its_query(self) -> None:
        query = "&amp;".join(f"key{n}=value{n}" for n in range(40))
        address = f"https://a.example/list?{query}#part"
        whole = address.replace("&amp;", "&")
        assert len(whole) > _storage.LONG_ADDRESS
        assert body(f'<a href="{address}">the list</a>') == (
            "[the list](https://a.example/list#part)"
        )
        assert body(f'<a href="{address}">{address}</a>') == whole
        assert body(f'<a href="{address}">https://a.exa...</a>') == (
            f"[https://a.exa...]({whole})"
        )

    def test_a_short_address_keeps_its_query(self) -> None:
        address = "https://a.example/list?" + "a" * (_storage.LONG_ADDRESS - 23)
        assert len(address) == _storage.LONG_ADDRESS
        assert body(f'<a href="{address}">x</a>') == f"[x]({address})"


class TestImages:
    """Verify a picture leaves its words or its name."""

    def test_an_image(self) -> None:
        file = '<ri:attachment ri:filename="a.png"/>'
        web = '<ri:url ri:value="https://a.example/b/c.png?d=1/2"/>'
        assert body(f'<ac:image ac:alt="A board">{file}</ac:image>') == (
            "[image: A board]"
        )
        assert body(f"<ac:image>{file}</ac:image>") == "[image: a.png]"
        assert body(f"<ac:image>{web}</ac:image>") == "[image: c.png]"
        assert body("<ac:image/>") == "[image]"

    def test_what_stands_for_a_thing_stands_apart_from_words(self) -> None:
        storage = "<p>see<ac:image/><ac:image/> (<ac:image/>)</p>"
        assert body(storage) == "see [image] [image] ([image])"

    def test_a_caption(self) -> None:
        storage = "<ac:image><ac:caption><p>The board</p></ac:caption></ac:image>"
        assert body(storage) == "The board\n\n[image]"


def named(file: str) -> str:
    """Return the parameter of a macro that shows the attachment *file*."""
    return (
        '<ac:parameter ac:name="name">'
        f'<ri:attachment ri:filename="{file}"/></ac:parameter>'
    )


class TestMacros:
    """Verify each macro leaves its body, or a word for what only the wiki shows."""

    @pytest.mark.parametrize("name", ["info", "note", "tip", "warning", "panel"])
    def test_a_box(self, name) -> None:
        inside = rich("<p>a</p><ul><li>b</li></ul>")
        head = name.capitalize()
        assert body(macro(name, inside, title="T")) == f"**{head}: T**\n\na\n\n- b"

    def test_a_box_with_no_title(self) -> None:
        assert body(macro("note", rich("a"))) == "**Note**\n\na"
        assert body(macro("panel", rich("a"))) == "a"

    @pytest.mark.parametrize("name", ["expand", "details", "section", "column"])
    def test_a_body_with_a_title(self, name) -> None:
        assert body("x" + macro(name, rich("a"), title="T") + "y") == (
            "x\n\n**T**\n\na\n\ny"
        )
        assert body("x" + macro(name, rich("a")) + "y") == "x\n\na\n\ny"

    def test_an_excerpt_stays_in_its_sentence(self) -> None:
        storage = f"<p>The {macro('excerpt', rich('tool'))}.</p>"
        assert body(storage) == "The tool."

    def test_a_box_in_a_cell(self) -> None:
        storage = table(f"<td>{macro('tip', rich('<p>a</p>'), title='T')}b</td>")
        assert body(storage) == "| **Tip: T** a b |\n|---|"

    def test_a_status(self) -> None:
        assert body(f"<p>It is{macro('status', title='DONE', colour='Green')}</p>") == (
            "It is [DONE]"
        )
        assert body(macro("status", colour="Green")) == "[Green]"
        assert body(macro("status")) == "[status]"

    def test_an_issue_and_a_list_of_issues(self) -> None:
        assert body(macro("jira", key="DEMO-1", server="x")) == "Jira DEMO-1"
        assert body(macro("jira", jqlQuery="project = DEMO")) == (
            "[Jira issues: project = DEMO]"
        )
        assert body(macro("jira")) == "[Jira issues]"
        assert body(macro("jirachart", jql="project%20%3D%20DEMO%0A")) == (
            "[Jira chart: project = DEMO]"
        )

    @pytest.mark.parametrize(
        "name", ["view-file", "viewpdf", "viewdoc", "viewppt", "viewxls", "multimedia"]
    )
    def test_a_file(self, name) -> None:
        assert body(macro(name, named("a b.pdf"))) == "[file: a b.pdf]"
        assert body(macro(name)) == "[file]"

    def test_a_diagram(self) -> None:
        assert body(macro("drawio", diagramName="flow")) == "[diagram: flow]"
        assert body(
            macro("drawio", diagramDisplayName="Flow", diagramName="flow-1")
        ) == ("[diagram: Flow]")
        assert body(macro("gliffy", name="flow")) == "[diagram: flow]"
        assert body(macro("drawio")) == "[diagram]"

    @pytest.mark.parametrize("name", ["include", "excerpt-include"])
    def test_a_page_that_the_wiki_shows_here(self, name) -> None:
        inside = (
            '<ac:parameter ac:name=""><ac:link><ri:page ri:content-title="Setup"/>'
            "</ac:link></ac:parameter>"
        )
        assert body(macro(name, inside)) == '[included page: "Setup"]'
        assert body(macro(name)) == "[included page]"

    def test_the_first_parameter_of_an_old_page(self) -> None:
        storage = (
            '<ac:macro ac:name="excerpt-include"><ac:default-parameter>Setup'
            "</ac:default-parameter></ac:macro>"
        )
        assert body(storage) == '[included page: "Setup"]'

    @pytest.mark.parametrize(
        "name",
        [
            "children",
            "contentbylabel",
            "pagetree",
            "profile-picture",
            "roadmap",
            "tasks-report-macro",
        ],
    )
    def test_what_only_the_wiki_shows(self, name) -> None:
        inside = '<ac:parameter ac:name="User"><ri:user ri:userkey="0"/></ac:parameter>'
        assert (
            body(macro(name, inside, all="true")) == f"[{name}: only on the wiki page]"
        )

    def test_a_widget(self) -> None:
        inside = (
            '<ac:parameter ac:name="url"><ri:url ri:value="https://a.example/v"/>'
            "</ac:parameter>"
        )
        assert body(macro("widget", inside)) == "[widget: https://a.example/v]"
        assert body(macro("widget")) == "[widget]"

    @pytest.mark.parametrize("name", ["toc", "anchor"])
    def test_what_holds_no_text_for_a_reader(self, name) -> None:
        storage = f"<p>a{macro(name, **{'maxLevel': '2'})}b</p>"
        assert body(storage) == "ab"

    def test_a_silent_macro_gives_its_page_to_no_link(self) -> None:
        inside = (
            '<ac:parameter ac:name="x"><ri:page ri:content-title="N"/></ac:parameter>'
        )
        silent = macro("anchor", inside)
        storage = f"<ac:link><ac:link-body>{silent}a</ac:link-body></ac:link>"
        assert body(storage) == "a"

    def test_a_caption_of_a_table_or_an_image(self) -> None:
        inner = table("<td>a</td>")
        assert body(macro("captioneditem", rich(inner), caption="Pins")) == (
            "**Caption: Pins**\n\n| a |\n|---|"
        )
        assert body(macro("captioneditem", rich(inner), **{"": "Pins"})) == (
            "**Caption: Pins**\n\n| a |\n|---|"
        )

    @pytest.mark.parametrize("values", [{}, {"other": "Pins"}])
    def test_a_caption_with_no_known_name_shows_that_it_is_there(self, values) -> None:
        inside = rich(table("<td>a</td>"))
        assert body(macro("captioneditem", inside, **values)) == (
            "**Caption**\n\n| a |\n|---|"
        )

    def test_a_reference_to_a_caption(self) -> None:
        assert body(f"<p>See{macro('caption-ref', name='Pins')}.</p>") == (
            "See [caption: Pins]."
        )
        assert body(macro("caption-ref")) == "[caption]"
        assert body(macro("caption-ref", **{"": "Pins"})) == "[caption: Pins]"

    def test_another_macro(self) -> None:
        assert body(macro("Chart-2", rich("<p>a</p>"), size="4")) == (
            "[macro Chart-2]\n\na"
        )
        assert body(macro("chart", title="T")) == "[macro chart: T]"
        assert body(macro("plantuml", plain("a -> b"))) == (
            "[macro plantuml]\n\n```plantuml\na -> b\n```"
        )
        assert body("<ac:structured-macro/>") == "[macro]"

    def test_a_macro_inside_a_macro_keeps_its_own_parameters(self) -> None:
        inner = macro("status", title="IN")
        assert body(macro("info", rich(f"{inner}"), title="OUT")) == (
            "**Info: OUT**\n\n[IN]"
        )

    def test_a_macro_with_more_than_one_body_names_itself_once(self) -> None:
        bodies = rich("a") + rich(f"b{rich('c')}")
        assert body(macro("info", bodies, title="T")) == ("**Info: T**\n\na\n\nb\n\nc")
        assert body(macro("jirachart", bodies + plain("d"), jql="%20")) == (
            "[Jira chart]\n\na\n\nb\n\nc\n\n```jirachart\nd\n```"
        )

    def test_parts_of_a_macro_with_no_macro(self) -> None:
        storage = '<ac:parameter ac:name="a">b</ac:parameter>' + plain("c") + rich("d")
        assert body(storage) == "c\n\nd"


NOTE = "**Note: This page "
"""The start of the note on a page that ish cannot convert."""


class TestPageThatCannotBeConverted:
    """Verify such a page keeps its title and its words, and says what is wrong."""

    @pytest.mark.parametrize(
        "storage",
        [
            "a <p>b</p><h1>c</h1></p>",
            "<p>a</q> <p>b</p><h1>c</h1>",
            "<p>a</p><p>b</p><h1>c</h1><p",
            "<p>a</p><p>b</p><h1>c</h1><p>",
        ],
    )
    def test_text_that_is_not_well_formed(self, storage) -> None:
        text = body(storage)
        assert text.startswith(f"{NOTE}is not well-formed")
        assert re.search(r"\na\s+b\s+c\b", text)

    def test_the_text_with_the_tags_removed(self) -> None:
        storage = (
            "<h1>A&nbsp;&lt;b&gt; &check; &nosuch; &#x41;&#66;</h1><p>c<b>d</b> 1 < 2 "
            "&#99999999999;</p><table><tr><td>e</td><td>f</td></tr></table>"
            f"{macro('code', plain('x<y> &amp; ]'), title='T')}<!-- g --><hr/>"
        )
        assert body(storage).split("\n\n", 1)[1] == (
            "A <b> \u2713 &nosuch; AB\ncd 1 < 2 &#99999999999;\ne f\nT\nx<y> &amp; ]\ng"
        )

    def test_the_text_opens_no_section(self) -> None:
        storage = "<p># a</p><p>``` b</p> ~~~c &#35; d <pre>\r# e\r\n## f</pre><p>"
        assert names(markdown("Handbook", storage, ADDRESS)) == ["Handbook"]

    def test_text_that_the_wiki_cut_inside_code(self) -> None:
        storage = "<ac:plain-text-body><![CDATA[a <b> &amp; c"
        assert body(storage).endswith("\n\na <b> &amp; c")

    def test_a_document_type_expands_nothing(self) -> None:
        bomb = '<!DOCTYPE r [<!ENTITY a "ha"><!ENTITY b "&a;&a;">]><p>&b;</p>'
        assert body(bomb).endswith("&b;")
        assert len(body(bomb)) < 300

    def test_no_entity_reads_a_file(self, tmp_path) -> None:
        secret = tmp_path / "secret"
        secret.write_text("hidden")
        storage = f'<!DOCTYPE r [<!ENTITY a SYSTEM "{secret}">]><p>&a;</p>'
        assert "hidden" not in body(storage)

    def test_a_page_cannot_close_the_root(self) -> None:
        assert body("</page><page>a").startswith(f"{NOTE}is not well-formed")


class TestLimits:
    """Verify a page past a limit names the limit, and costs little."""

    def test_the_depth(self) -> None:
        most = _storage.MAX_DEPTH
        assert body("<b>" * most + "a" + "</b>" * most) == "**a**"
        deep = body("<b>" * 10_000 + "a" + "</b>" * 10_000)
        assert deep == (
            f"{NOTE}nests more than 200 elements, so its text has no structure here.**"
            "\n\na"
        )

    def test_the_columns(self, monkeypatch) -> None:
        monkeypatch.setattr(_storage, "MAX_COLUMNS", 3)
        assert body(table("<td>a</td>" * 3)) == "| a | a | a |\n|---|---|---|"
        text = body(table("<td>a</td>" * 4))
        assert text.startswith(f"{NOTE}has a table of more than 3 columns")
        assert text.endswith("a a a a")

    def test_the_cells_of_one_page(self, monkeypatch) -> None:
        monkeypatch.setattr(_storage, "MAX_CELLS", 4)
        assert not body(table("<td>a</td>") * 4).startswith(NOTE)
        text = body(table("<td>a</td>") * 5)
        assert text.startswith(f"{NOTE}has tables of more than 4 cells")

    def test_a_cell_over_ten_million_rows(self) -> None:
        storage = table('<td rowspan="10000000">a</td><td>b</td>', *["<td>c</td>"] * 9)
        assert body(storage).splitlines()[2:] == ["| a | c |"] * 9

    def test_a_cell_over_rows_counts_each_time(self, monkeypatch) -> None:
        monkeypatch.setattr(_storage, "MAX_CELLS", 50)
        storage = table('<td rowspan="10000000">a</td>' * 5, *[""] * 9)
        assert not body(storage).startswith(NOTE)
        storage = table('<td rowspan="10000000">a</td>' * 5, *[""] * 10)
        assert body(storage).startswith(f"{NOTE}has tables of more than 50 cells")

    def test_text_that_repeats_past_the_limit(self, monkeypatch) -> None:
        monkeypatch.setattr(_storage, "MAX_CHARS", 20_000)
        storage = table(f'<td rowspan="99">{"a" * 5_000}</td>', *["<td>b</td>"] * 9)
        text = markdown("Handbook", storage, ADDRESS)
        assert "makes more than 20,000 characters of text" in text
        assert len(text) <= 20_000

    def test_a_long_link_around_a_table_fills_no_memory(self) -> None:
        address = "https://a.example/" + "b" * 1_000_000
        cells = "<td>c</td>" * 900
        storage = f'<a href="{address}"><table><tr>{cells}</tr></table></a>'
        tracemalloc.start()
        try:
            text = body(storage)
            _now, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert "makes more than 16,777,216 characters of text" in text
        assert peak < 64 * 1024 * 1024

    def test_deep_lists_past_the_limit(self, monkeypatch) -> None:
        monkeypatch.setattr(_storage, "MAX_CHARS", 20_000)
        storage = "<ul><li>" * 90 + "<p>a</p>" * 200 + "</li></ul>" * 90
        text = markdown("Handbook", storage, ADDRESS)
        assert "makes more than 20,000 characters of text" in text

    def test_the_characters_of_a_page(self, monkeypatch) -> None:
        monkeypatch.setattr(_storage, "MAX_CHARS", 1_000)
        assert body("a" * 900) == "a" * 900
        assert body("a" * 1_001) == (
            f"{NOTE}holds more than 1,000 characters, so its text is only on the wiki "
            "page.**"
        )

    def test_plain_text_never_passes_the_limit(self, monkeypatch) -> None:
        monkeypatch.setattr(_storage, "MAX_CHARS", 1_000)
        text = markdown("Handbook", "# a\n" * 249 + "</p>", ADDRESS)
        assert len(text) == 1_000
        assert "is not well-formed" in text

    def test_the_attributes_of_a_tag(self) -> None:
        storage = "<p " + " ".join(f'a{n}="b>"' for n in range(100_000)) + ">c</p>"
        text = body(storage)
        assert text.startswith(f"{NOTE}has a tag of more than 10,000 attributes")

    def test_a_long_tag_with_few_attributes(self) -> None:
        address = "https://a.example/" + "b" * 100_000
        assert body(f'<a href="{address}">c</a>') == f"[c]({address})"

    def test_the_different_names(self) -> None:
        storage = "".join(f"<a{n}/>" for n in range(10_001)) + "b"
        text = body(storage)
        assert text.startswith(f"{NOTE}has more than 10,000 different names")

    def test_code_with_many_equal_signs_is_no_tag(self) -> None:
        code = "a <b\n" + "=" * 80_000
        assert body(macro("code", plain(code))) == f"```\n{code}\n```"

    def test_a_large_page_takes_little_memory(self) -> None:
        storage = "<p>one two three four</p>" * 20_000
        tracemalloc.start()
        try:
            markdown("Handbook", storage, ADDRESS)
            _now, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 20 * len(storage)


def kept(storage: str) -> int:
    """Return the bytes that stay in memory after ten pages such as *storage*.

    Put another number in each page, because a cache keeps equal texts once.
    Stop the collector, because it frees a page that refers to itself only later.
    """
    gc.collect()
    gc.disable()
    tracemalloc.start()
    try:
        for number in range(10):
            markdown("Handbook", storage.replace("NUMBER", str(number)), ADDRESS)
        now, _peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        gc.enable()
    return now


class TestMemoryAfterAPage:
    """Verify nothing of a page stays in memory once its text is there."""

    LONG = "b" * 500_000

    @pytest.mark.parametrize("site", ["https://a.example", ""])
    def test_a_long_address(self, site) -> None:
        address = f"{site}/NUMBER/{self.LONG}"
        assert kept(f'<a href="{address}">x</a>') < len(self.LONG)

    @pytest.mark.parametrize(
        "end",
        [
            "<p>",
            "<b>" * 300,
            "<p><b>a",
            "<table><tr><td>a",
            '<ac:structured-macro ac:name="code"><ac:plain-text-body>a',
        ],
        ids=["paragraph", "depth", "mark", "cell", "code"],
    )
    def test_a_page_that_cannot_be_converted(self, end) -> None:
        storage = f"<p>NUMBER {self.LONG}</p>{end}"
        assert body(storage).startswith(NOTE)
        assert kept(storage) < len(self.LONG)


def steps(storage: str) -> int:
    """Return how many instructions of Python it takes to convert *storage*.

    The count is the same on a slow and on a busy machine.
    """
    count = 0

    def step(_code: object, _offset: int) -> None:
        nonlocal count
        count += 1

    monitoring = sys.monitoring
    tool, event = monitoring.PROFILER_ID, monitoring.events.INSTRUCTION
    monitoring.use_tool_id(tool, "steps")
    try:
        monitoring.register_callback(tool, event, step)
        monitoring.set_events(tool, event)
        markdown("Handbook", storage, ADDRESS)
    finally:
        monitoring.set_events(tool, 0)
        monitoring.register_callback(tool, event, None)
        monitoring.free_tool_id(tool)
    return count


class TestTimeOfAPage:
    """Verify a short text never hides long work, which no limit would stop."""

    @pytest.mark.parametrize("level", ["blockquote", "li"])
    def test_a_heading_in_many_levels_costs_what_another_one_does(self, level) -> None:
        def each(levels: int) -> int:
            """Return the instructions of 100 more headings."""
            start, end = f"<{level}>" * levels, f"</{level}>" * levels
            few, many = (
                steps(start + "<h1>a</h1>" * count + end) for count in (100, 200)
            )
            return many - few

        assert each(190) < 1.2 * each(1)

    @pytest.mark.parametrize(
        ("start", "sign"),
        [("https://a.example/?", "b"), ("https://a.example/?", "/"), ("script:", "b")],
    )
    def test_a_link_around_many_lines_reads_its_address_once(self, start, sign) -> None:
        address = start + sign * 8_000_000
        lines = "<p>a</p>" * 10_000
        web = f'<a href="{address}">{lines}</a>'
        wiki = f'<ac:link><ri:url ri:value="{address}"/>{lines}</ac:link>'
        for storage in (web, wiki):
            began = time.process_time()
            markdown("Handbook", storage, ADDRESS)
            assert time.process_time() - began < 1


SAMPLE = (
    "<ac:layout><ac:layout-section><ac:layout-cell><h1>A &amp; b</h1>"
    f"{macro('info', rich('<p>c <strong>d</strong></p>'), title='T')}"
    f"{macro('code', plain(chr(10).join(('# e', '```'))), language='c')}"
    "<table><tr><td rowspan='2'>f</td><td>g|h</td></tr><tr><td>i</td></tr></table>"
    '<ol><li>j<ul><li><a href="/k?l=1">m</a></li></ul></li></ol>'
    '<p><ac:link><ri:page ri:content-title="N"/></ac:link>&nbsp;<code>o`</code></p>'
    "<h2>P</h2></ac:layout-cell></ac:layout-section></ac:layout>"
)


class TestAnyPage:
    """Verify a page of any content gives a text, the same each time."""

    def test_the_same_page_gives_the_same_bytes(self) -> None:
        first = markdown("Handbook", SAMPLE, ADDRESS).encode()
        assert markdown("Handbook", SAMPLE, ADDRESS).encode() == first
        assert names(first.decode()) == [
            "Handbook",
            "Handbook > A & b",
            "Handbook > A & b > P",
        ]

    def test_a_damaged_page_never_fails(self) -> None:
        for damaged in mutations(SAMPLE.encode(), 1_500):
            text = markdown("Handbook", damaged.decode("utf-8", "replace"), ADDRESS)
            assert names(text)[0] == "Handbook"
            assert "\r" not in text
            assert "\x00" not in text
            assert text.encode()
