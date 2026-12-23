"""Test the YAML and JSON parser."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from ish.adapters.parser import _structured
from ish.adapters.parser._limits import CountLimited
from ish.adapters.parser._structured import StructuredParser
from ish.adapters.parser.json import json_parser as build_json
from ish.adapters.parser.yaml import yaml_parser as build_yaml
from ish.application.ports.parser import ParseError, Parser, PastBound

YML = Path("spec.yaml")
JSN = Path("data.json")


@pytest.fixture()
def yaml_parser() -> StructuredParser:
    return build_yaml()


@pytest.fixture()
def json_parser() -> StructuredParser:
    return build_json()


class TestIdentity:
    """Verify both flavors satisfy the port and claim their suffixes."""

    def test_satisfy_the_port(self, yaml_parser, json_parser) -> None:
        assert isinstance(yaml_parser, Parser)
        assert isinstance(json_parser, Parser)

    def test_yaml_suffixes(self, yaml_parser) -> None:
        assert yaml_parser.suffixes == {".yaml", ".yml"}
        assert yaml_parser.language == "yaml"

    def test_json_suffixes(self, json_parser) -> None:
        assert json_parser.suffixes == {".json"}
        assert json_parser.language == "json"

    def test_flavors_do_not_collide(self, yaml_parser, json_parser) -> None:
        assert not (yaml_parser.suffixes & json_parser.suffixes)


class TestWholeDocument:
    """Verify a document describing one thing stays one chunk.

    A mapping is the attributes of a single thing. Splitting it would
    scatter that thing across several vectors.
    """

    SOURCE = "name: A test\nversion: 3\nenabled: true\n"

    def test_one_chunk(self, yaml_parser) -> None:
        assert len(yaml_parser.parse(YML, self.SOURCE)) == 1

    def test_text_is_the_whole_file(self, yaml_parser) -> None:
        assert yaml_parser.parse(YML, self.SOURCE)[0].text == self.SOURCE

    def test_line_range_covers_the_file(self, yaml_parser) -> None:
        chunk = yaml_parser.parse(YML, self.SOURCE)[0]
        assert (chunk.start_line, chunk.end_line) == (1, 3)

    def test_kind_and_language(self, yaml_parser) -> None:
        chunk = yaml_parser.parse(YML, self.SOURCE)[0]
        assert chunk.kind == "document"
        assert chunk.language == "yaml"

    def test_a_list_of_plain_values_is_not_a_list_of_things(self, yaml_parser) -> None:
        """Tags belong to the document, not to themselves."""
        source = "name: A test\ntags:\n  - one\n  - two\n"
        assert len(yaml_parser.parse(YML, source)) == 1


class TestListOfThings:
    """Verify a document listing several things becomes several chunks.

    Measured on a real specification corpus: one chunk per test case
    rather than per file moved top-one retrieval from 30% to 90%.
    """

    SOURCE = (
        "metadata:\n"
        "  description: A test\n"
        "cases:\n"
        "  - purpose: reads the flash\n"
        "    step: one\n"
        "  - purpose: writes the flash\n"
        "    step: two\n"
    )

    def test_one_chunk_per_entry(self, yaml_parser) -> None:
        chunks = yaml_parser.parse(YML, self.SOURCE)
        assert len(chunks) == 3

    def test_each_entry_names_itself(self, yaml_parser) -> None:
        symbols = [c.symbol for c in yaml_parser.parse(YML, self.SOURCE)]
        assert any("reads the flash" in s for s in symbols)
        assert any("writes the flash" in s for s in symbols)

    def test_the_document_title_leads_each_name(self, yaml_parser) -> None:
        chunks = yaml_parser.parse(YML, self.SOURCE)
        assert all(c.symbol.startswith("A test") for c in chunks)

    def test_splitting_stops_at_the_things(self, yaml_parser) -> None:
        """An entry's own fields must not become chunks of their own."""
        source = (
            "cases:\n"
            "  - purpose: one\n"
            "    steps:\n"
            "      - do: a\n"
            "      - do: b\n"
            "  - purpose: two\n"
            "    steps:\n"
            "      - do: c\n"
        )
        chunks = yaml_parser.parse(YML, source)
        assert len(chunks) == 2

    def test_no_content_is_lost(self, yaml_parser) -> None:
        chunks = yaml_parser.parse(YML, self.SOURCE)
        covered: set[int] = set()
        for c in chunks:
            covered.update(range(c.start_line, c.end_line + 1))
        carries = {
            n
            for n, line in enumerate(self.SOURCE.splitlines(), 1)
            if any(ch.isalnum() for ch in line)
        }
        assert carries <= covered


class TestNaming:
    """Verify the document names itself when it can."""

    def test_nested_metadata_description(self, yaml_parser) -> None:
        """The shape this parser was built for."""
        source = "metadata:\n  description: Smoke test for flash\ncases: []\n"
        assert yaml_parser.parse(YML, source)[0].symbol == "Smoke test for flash"

    def test_top_level_title(self, yaml_parser) -> None:
        assert yaml_parser.parse(YML, "title: My Doc\nx: 1\n")[0].symbol == "My Doc"

    def test_name_is_preferred_over_description(self, yaml_parser) -> None:
        source = "name: Short\ndescription: Much longer text\n"
        assert yaml_parser.parse(YML, source)[0].symbol == "Short"

    def test_falls_back_to_the_file_stem(self, yaml_parser) -> None:
        chunk = yaml_parser.parse(Path("dir/settings.yaml"), "a: 1\n")[0]
        assert chunk.symbol == "settings"

    def test_a_blank_title_is_not_used(self, yaml_parser) -> None:
        assert yaml_parser.parse(YML, "title: '   '\na: 1\n")[0].symbol == "spec"

    def test_a_non_string_title_is_not_used(self, yaml_parser) -> None:
        assert yaml_parser.parse(YML, "name: 42\n")[0].symbol == "spec"

    def test_a_sequence_document_uses_the_stem(self, yaml_parser) -> None:
        assert yaml_parser.parse(YML, "- one\n- two\n")[0].symbol == "spec"


class TestJson:
    """Verify JSON, which YAML is a superset of."""

    def test_object_is_parsed(self, json_parser) -> None:
        source = '{"name": "config", "value": 1}\n'
        chunk = json_parser.parse(JSN, source)[0]
        assert chunk.symbol == "config"
        assert chunk.language == "json"

    def test_array_is_parsed(self, json_parser) -> None:
        assert len(json_parser.parse(JSN, "[1, 2, 3]\n")) == 1

    def test_nested_object(self, json_parser) -> None:
        source = '{"metadata": {"description": "A thing"}}\n'
        assert json_parser.parse(JSN, source)[0].symbol == "A thing"


class TestFailures:
    """Verify that a broken document is reported, not embedded."""

    def test_malformed_yaml_raises(self, yaml_parser) -> None:
        with pytest.raises(ParseError):
            yaml_parser.parse(YML, "key: [unclosed\n  bad: : :\n")

    def test_malformed_json_raises(self, json_parser) -> None:
        with pytest.raises(ParseError):
            json_parser.parse(JSN, '{"a": [1, 2,,]}\n')

    def test_the_reason_is_one_line(self, yaml_parser) -> None:
        """A multi-line reason would break the per-file warning."""
        with pytest.raises(ParseError) as exc_info:
            yaml_parser.parse(YML, "a: [\nb: :\n")
        assert "\n" not in str(exc_info.value)

    def test_empty_file(self, yaml_parser) -> None:
        assert yaml_parser.parse(YML, "") == []

    def test_whitespace_only(self, yaml_parser) -> None:
        assert yaml_parser.parse(YML, "\n  \n") == []

    def test_comments_only_is_not_an_error(self, yaml_parser) -> None:
        """A valid document that holds nothing yields no chunk to search."""
        chunks = yaml_parser.parse(YML, "# just a comment\n")
        assert chunks[0].symbol == "spec"


class TestOversizedDocuments:
    """Verify a document too large to embed is split, not truncated.

    An embedding model reads a fixed number of tokens and drops the
    rest without saying so, which left most of a large document
    unsearchable while looking indexed.
    """

    def _big(self, cases: int, filler: int) -> str:
        body = "".join(
            f"  - purpose: case number {i}\n    body: {'x' * filler}\n"
            for i in range(cases)
        )
        return f"metadata:\n  description: A large spec\ncases:\n{body}"

    def test_a_small_document_with_no_entries_stays_whole(self, yaml_parser) -> None:
        """Size alone must not divide a document that describes one thing."""
        chunks = yaml_parser.parse(YML, "name: small\nvalue: 1\n")
        assert len(chunks) == 1
        assert chunks[0].kind == "document"

    def test_a_large_document_is_split(self, yaml_parser) -> None:
        chunks = yaml_parser.parse(YML, self._big(cases=40, filler=900))
        assert len(chunks) > 1

    def test_no_piece_exceeds_the_limit(self, yaml_parser) -> None:
        from ish.adapters.parser._structured import MAX_CHUNK_CHARS

        chunks = yaml_parser.parse(YML, self._big(cases=40, filler=900))
        assert all(len(c.text) <= MAX_CHUNK_CHARS for c in chunks)

    def test_no_content_is_lost(self, yaml_parser) -> None:
        """Splitting must not lose content, which is the bug it fixes.

        Structural punctuation may fall between pieces. A line carrying
        a word may not.
        """
        source = self._big(cases=40, filler=900)
        chunks = yaml_parser.parse(YML, source)

        covered: set[int] = set()
        for c in chunks:
            covered.update(range(c.start_line, c.end_line + 1))

        carries_content = {
            n
            for n, line in enumerate(source.splitlines(), 1)
            if any(ch.isalnum() for ch in line)
        }
        assert carries_content <= covered

    def test_the_container_key_is_kept(self, yaml_parser) -> None:
        """The key naming a split container must land in its first part."""
        chunks = yaml_parser.parse(YML, self._big(cases=40, filler=900))
        assert any("cases:" in c.text for c in chunks)

    def test_each_piece_names_itself(self, yaml_parser) -> None:
        chunks = yaml_parser.parse(YML, self._big(cases=40, filler=900))
        symbols = [c.symbol for c in chunks]
        assert len(set(symbols)) == len(symbols)
        assert any("case number 7" in s for s in symbols)

    def test_the_document_title_leads_every_name(self, yaml_parser) -> None:
        chunks = yaml_parser.parse(YML, self._big(cases=40, filler=900))
        assert all(c.symbol.startswith("A large spec") for c in chunks)

    def test_a_split_piece_is_a_section(self, yaml_parser) -> None:
        chunks = yaml_parser.parse(YML, self._big(cases=40, filler=900))
        assert {c.kind for c in chunks} == {"section"}

    def test_an_unsplittable_value_is_reported(self, yaml_parser, caplog) -> None:
        """One enormous scalar cannot be divided, so say so."""
        source = f"metadata:\n  description: Huge\nblob: {'x' * 40000}\n"
        with caplog.at_level("WARNING"):
            chunks = yaml_parser.parse(YML, source)
        assert chunks
        assert "cannot be divided" in caplog.text

    def test_many_unsplittable_values_make_one_warning(
        self, yaml_parser, caplog
    ) -> None:
        """A generated document holds thousands. Report the file, not each one."""
        rows = "\n".join(
            f"  - name: row {i}\n    blob: {'x' * 9000}" for i in range(12)
        )
        source = f"metadata:\n  description: Many\nrows:\n{rows}\n"
        with caplog.at_level("WARNING"):
            yaml_parser.parse(YML, source)
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert "12 values cannot be divided" in warnings[0].getMessage()
        assert "the largest Many > rows > row 0 > blob" in warnings[0].getMessage()

    def test_a_large_json_document_is_split(self, json_parser) -> None:
        import json as json_module

        payload = {
            "name": "big",
            "items": [{"name": f"item {i}", "data": "y" * 900} for i in range(40)],
        }
        chunks = json_parser.parse(JSN, json_module.dumps(payload, indent=2))
        assert len(chunks) > 1


class TestUnnamedParts:
    """Verify a part with nothing to name it still gets an identity."""

    def test_a_sequence_of_values_is_numbered(self, yaml_parser) -> None:
        entries = "".join(f"  - {'v' * 900}\n" for _ in range(40))
        chunks = yaml_parser.parse(YML, f"name: Plain\nitems:\n{entries}")

        assert len(chunks) > 1
        assert any(c.symbol.endswith("[0]") for c in chunks)

    def test_a_mapping_without_a_title_key_uses_its_index(self, yaml_parser) -> None:
        entries = "".join(f"  - value: {'v' * 900}\n" for _ in range(40))
        chunks = yaml_parser.parse(YML, f"name: Plain\nitems:\n{entries}")
        assert any("[1]" in c.symbol for c in chunks)


class TestTheCapIsAnAttribute:
    """Verify the composition root can hand the parser a wider window."""

    def test_the_default_is_the_measured_cap(self, yaml_parser) -> None:
        from ish.adapters.parser._limits import MAX_CHUNK_CHARS

        assert yaml_parser.limit == MAX_CHUNK_CHARS

    def test_a_smaller_cap_divides_a_document_size_alone_left_whole(
        self, yaml_parser
    ) -> None:
        source = "name: small\nvalue: 1\nother: 2\n"
        assert len(yaml_parser.parse(YML, source)) == 1
        yaml_parser.limit = 12
        assert len(yaml_parser.parse(YML, source)) > 1


class TestAFileWithNoFinalNewline:
    """The last entry of a file keeps its last line when LF does not end it."""

    def test_the_last_yaml_entry_keeps_its_last_line(self, yaml_parser) -> None:
        source = "- name: a\n  v: 0\n- name: b\n  v: 1"
        chunks = yaml_parser.parse(YML, source)
        last = chunks[-1]
        assert last.symbol == "spec > b"
        assert (last.start_line, last.end_line) == (3, 4)
        assert last.text == "- name: b\n  v: 1"
        assert "".join(c.text for c in chunks) == source

    def test_the_last_json_entry_keeps_its_last_line(self, json_parser) -> None:
        source = '[\n  {"name": "a",\n   "v": 0},\n  {"name": "b",\n   "v": 1}\n]'
        chunks = json_parser.parse(JSN, source)
        last = chunks[-1]
        assert last.symbol == "data > b"
        assert (last.start_line, last.end_line) == (4, 5)
        assert last.text == '  {"name": "b",\n   "v": 1}\n'

    def test_a_final_newline_gives_the_same_range(self, yaml_parser) -> None:
        source = "- name: a\n  v: 0\n- name: b\n  v: 1"
        bare = yaml_parser.parse(YML, source)
        ended = yaml_parser.parse(YML, source + "\n")
        assert [(c.start_line, c.end_line) for c in bare] == [
            (c.start_line, c.end_line) for c in ended
        ]

    def test_a_flow_entry_ends_on_the_line_of_its_closing_mark(
        self, json_parser
    ) -> None:
        source = '[\n  {"name": "a",\n   "v": 0},\n  {"name": "b",\n   "v": 1}\n]\n'
        spans = [(c.start_line, c.end_line) for c in json_parser.parse(JSN, source)]
        assert spans == [(1, 3), (4, 5)]

    def test_cuddled_json_entries_share_the_line_that_closes_one(
        self, json_parser
    ) -> None:
        # One line holds the end of "a" and the start of "b". A chunk is a
        # range of whole lines, so both chunks hold that line.
        source = '[{\n "name": "a"\n}, {\n "name": "b"\n}]'
        first, second = json_parser.parse(JSN, source)
        assert (first.start_line, first.end_line) == (1, 3)
        assert (second.start_line, second.end_line) == (3, 5)


class TestAValueThatItsTypeDoesNotAccept:
    """Verify a bad date or number costs its document no chunk.

    Only a text names a document, so the parser needs no such value.
    PyYAML raises a ValueError for the date.
    """

    @pytest.mark.parametrize(
        "value",
        [
            pytest.param("2024-13-45", id="no such date"),
            pytest.param("!!timestamp soon", id="no date"),
            pytest.param("0x_", id="no digit"),
            pytest.param("!!int many", id="no integer"),
            pytest.param("!!bool perhaps", id="no flag"),
            pytest.param("9" * 5_000, id="more digits than int reads"),
            pytest.param("1" + ":00" * 400 + ".5", id="past a float"),
        ],
    )
    def test_the_document_keeps_its_chunks_and_its_title(
        self, yaml_parser, value: str
    ) -> None:
        source = (
            f"title: Plan\nsteps:\n  - name: one\n    due: {value}\n  - name: two\n"
        )
        assert [c.symbol for c in yaml_parser.parse(YML, source)] == [
            "Plan > title",
            "Plan > steps > one",
            "Plan > steps > two",
        ]

    def test_a_long_number_in_json(self, json_parser) -> None:
        (chunk,) = json_parser.parse(JSN, '{"title": "T", "n": ' + "9" * 5_000 + "}")
        assert chunk.symbol == "T"

    def test_a_date_does_not_name_a_document(self, yaml_parser) -> None:
        assert yaml_parser.parse(YML, "title: 2024-13-45\n")[0].symbol == "spec"

    def test_a_list_with_the_tag_of_a_number_does_not_parse(self, yaml_parser) -> None:
        with pytest.raises(ParseError, match="expected a scalar node"):
            yaml_parser.parse(YML, "a: !!int [1]\n")


class TestAValueThatNestsWithNoEnd:
    """Verify a document no walk can finish is one that does not parse."""

    @pytest.mark.parametrize(
        "source",
        [
            pytest.param("&a [*a]", id="a list in itself"),
            pytest.param("a: &a {b: {c: *a}}", id="a mapping below itself"),
            pytest.param("&a {<<: *a}", id="a merge of itself"),
        ],
    )
    def test_an_alias_that_holds_itself(self, yaml_parser, source: str) -> None:
        with pytest.raises(ParseError, match="names a value that holds the alias"):
            yaml_parser.parse(YML, source)

    def test_brackets_past_the_recursion_limit(self, json_parser) -> None:
        with pytest.raises(PastBound, match="nest too deep"):
            json_parser.parse(JSN, "[" * 1_200 + "]" * 1_200)

    def test_a_chain_of_aliases_keeps_its_chunk(self, yaml_parser) -> None:
        """No line nests, and each value holds the one before it."""
        links = "".join(f"a{n}: &a{n} {{x: *a{n - 1}}}\n" for n in range(1, 300))
        yaml_parser.limit = 100_000
        (chunk,) = yaml_parser.parse(YML, "a0: &a0 {x: 1}\n" + links)
        assert chunk.end_line == 300


class TestAliasesThatMultiply:
    """Verify the aliases of a document cannot outgrow the machine.

    Each level names the level before it several times, so a file of
    1.1 KB stands for more values than a machine holds.
    """

    @staticmethod
    def levels(count: int, width: int) -> str:
        first = "a0: &a0 [{x: 1}]\n"
        return first + "".join(
            f"a{n}: &a{n} [{', '.join([f'*a{n - 1}'] * width)}]\n"
            for n in range(1, count + 1)
        )

    def test_a_document_past_the_bound_does_not_parse(
        self, yaml_parser, monkeypatch
    ) -> None:
        monkeypatch.setattr(_structured, "MAX_REPEATED", 100)
        with pytest.raises(PastBound, match="aliases repeat .* more than 100"):
            yaml_parser.parse(YML, self.levels(6, 3))

    def test_the_count_follows_no_alias_twice(self, yaml_parser) -> None:
        """Forty levels of nine stand for 9 ** 40 values, counted at once."""
        with pytest.raises(PastBound, match="aliases repeat"):
            yaml_parser.parse(YML, self.levels(40, 9))

    def test_merge_keys_that_multiply_do_not_parse(self, yaml_parser) -> None:
        merges = "".join(
            f"a{n}: &a{n} {{<<: [*a{n - 1}, *a{n - 1}]}}\n" for n in range(1, 40)
        )
        with pytest.raises(PastBound, match="aliases repeat"):
            yaml_parser.parse(YML, "a0: &a0 {x: 1}\n" + merges)

    def test_an_alias_of_a_real_document_keeps_its_chunks(self, yaml_parser) -> None:
        source = (
            "base: &base\n  image: python\n"
            "jobs:\n  - name: test\n    <<: *base\n  - name: lint\n    <<: *base\n"
        )
        assert [c.symbol for c in yaml_parser.parse(YML, source)] == [
            "spec > base",
            "spec > jobs > test",
            "spec > jobs > lint",
        ]

    def test_the_aliases_of_one_value_share_its_text(self, yaml_parser) -> None:
        """5,000 aliases of 1 MB stand for 5 GB, held once."""
        source = "a: &a\n  x: one\n  y: two\nitems:\n  - *a\n  - *a\n  - *a\n"
        chunks = {c.symbol: c.text for c in yaml_parser.parse(YML, source)}
        second, third = chunks["spec > items > [1]"], chunks["spec > items > [2]"]
        assert second == "a: &a\n  x: one\n  y: two\n"
        assert second is third


class TestADocumentOfManyShortValues:
    """4 MB of short lists took 61 s and 2.7 GB for one chunk."""

    @pytest.fixture(autouse=True)
    def low(self, monkeypatch) -> None:
        monkeypatch.setattr(_structured, "MAX_TOKENS", 1_000)

    @pytest.mark.parametrize(
        "source",
        [
            pytest.param("[" + "1," * 2_000 + "1]", id="numbers"),
            pytest.param("[" + "[1,2]," * 1_000 + "1]", id="pairs"),
            pytest.param("- 1\n" * 2_000, id="lines"),
            pytest.param("[" + "{}," * 2_000 + "1]", id="empty"),
            pytest.param("- &a 1\n" + "- *a\n" * 2_000, id="aliases"),
        ],
    )
    def test_the_document_is_past_the_bound(self, yaml_parser, source: str) -> None:
        with pytest.raises(PastBound, match="more than 1000 values and signs"):
            yaml_parser.parse(YML, source)

    def test_the_reader_stops_at_the_bound(self, yaml_parser) -> None:
        """The end of the document does not parse, and no one reads it."""
        with pytest.raises(PastBound):
            yaml_parser.parse(YML, "[" + "1," * 2_000 + "}")

    def test_it_is_one_chunk_with_its_name(self, json_parser, caplog) -> None:
        limited = CountLimited(json_parser, limit=1_000, head=8_000)
        (chunk,) = limited.parse(JSN, "[" + "1," * 5_000 + "1]")
        assert (chunk.kind, chunk.symbol) == ("file", "data.json")
        assert len(chunk.text) == 8_000
        assert "values and signs" in caplog.text

    def test_a_long_document_of_few_values_keeps_its_chunks(self, yaml_parser) -> None:
        source = "".join(f"- name: n{n}\n  text: {'x ' * 999}\n" for n in range(9))
        assert len(yaml_parser.parse(YML, source)) == 9

    def test_each_document_gets_the_whole_bound(self, yaml_parser) -> None:
        for _ in range(3):
            assert len(yaml_parser.parse(YML, "- a: 1\n" * 100)) == 100


class TestSpacesAfterTheLastValue:
    """300 open keys above 4 MB of spaces took 39 s.

    Each open key ends after the spaces, and each stepped back over them.
    """

    def test_the_spaces_are_read_once(self) -> None:
        reads: list[int] = []

        class Counted(str):
            def __getitem__(self, at) -> str:
                reads.append(at)
                return super().__getitem__(at)

        source = Counted("a:\n  b: 1\n" + " " * 50)
        numbers = _structured._Numbers(source)
        end = SimpleNamespace(index=len(source))
        assert [numbers.last(end) for _ in range(5)] == [2] * 5
        assert len(reads) == 51
