"""Test the MCP chunk source against a real ish server on a free port."""

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import pytest

from ish import bootstrap
from ish.adapters.chunk_source.mcp import McpChunkSource
from ish.application.ports.chunk_source import (
    ChunkSource,
    ChunkSourceError,
    Found,
    SourceTooOld,
)
from ish.interfaces.mcp import server as server_module
from ish.interfaces.protocol import Reply, Tool
from ish.settings import MCP_TOKEN_ENV_VAR, Settings
from tests.unit.interfaces.mcp.test_mcp_http import TOKEN, Running


class Embedder:
    model_name = "fake"

    def embed_documents(self, texts):
        return [[float(len(text)), 1.0] for text in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0]


@pytest.fixture(scope="module")
def served(tmp_path_factory) -> Iterator[Running]:
    # One server for the module. Stopping one waits out its poll interval.
    tree = tmp_path_factory.mktemp("tree")
    (tree / "exposure.md").write_text(
        "# Exposure\n\nThe Auto Exposure (AE) block runs before the gain.\n"
    )
    settings = replace(
        Settings(),
        no_cache=True,
        git=False,
        cache_dir=str(tmp_path_factory.mktemp("idx")),
        link_base="https://docs.example.invalid/tree",
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bootstrap, "build_embedder", lambda s: Embedder())
        tools = server_module.IshTools(settings, tree, over_http=True)
        made = Running(tools.tools())
        yield made
        made.close()
        tools.close()


def _source(running: Running) -> McpChunkSource:
    return McpChunkSource(f"{running.url}/mcp", TOKEN, MCP_TOKEN_ENV_VAR, timeout=10)


def _serving(name: str, answer) -> Running:
    return Running([Tool(name, "Answer.", {"type": "object"}, answer)])


def _arguments(running: Running) -> dict:
    return json.loads(running.calls[-1])["params"]["arguments"]


class TestPort:
    def test_the_adapter_satisfies_the_port(self, served: Running) -> None:
        assert isinstance(_source(served), ChunkSource)

    def test_the_host_names_the_server(self, served: Running) -> None:
        assert _source(served).host == served.url.removeprefix("http://")

    def test_the_version_is_empty_before_the_first_call(self, served: Running) -> None:
        assert _source(served).version == ""

    def test_the_version_is_what_the_server_reports(self, served: Running) -> None:
        source = _source(served)
        source.search("exposure", 5, "plain")
        assert source.version == "0"

    def test_an_empty_token_names_the_variable(self, served: Running) -> None:
        with pytest.raises(ChunkSourceError, match=MCP_TOKEN_ENV_VAR):
            McpChunkSource(f"{served.url}/mcp", "", MCP_TOKEN_ENV_VAR)


class TestSearch:
    def test_the_lines_are_the_lines_of_the_server(self, served: Running) -> None:
        text = _source(served).search("exposure", 5, "plain").text
        (line,) = text.splitlines()
        assert line.endswith("exposure.md:1-3  document  Exposure")

    def test_the_shape_reaches_the_server(self, served: Running) -> None:
        text = _source(served).search("exposure", 5, "grep").text
        (line,) = text.splitlines()
        assert line.startswith("exposure.md:1:")

    def test_a_search_that_finds_nothing_returns_no_text(self, served: Running) -> None:
        found = _source(served).search("exposure", 5, "plain", lang=["python"])
        assert found == Found("")

    def test_the_reason_of_an_empty_list_travels(self, served: Running) -> None:
        found = _source(served).search("exposure type:c", 5, "plain")
        assert found.text == ""
        assert found.nothing == {
            "text": "No type has the name c.",
            "step": "Press Tab after type: to see the names.",
        }
        assert found.typing

    @pytest.mark.parametrize(
        "nothing",
        [None, "x", {}, {"text": ""}, {"text": 3, "step": "a"}, {"step": "a"}],
        ids=["none", "text", "empty", "blank", "type", "step"],
    )
    def test_a_reason_in_another_shape_is_dropped(self, nothing) -> None:
        """An older server sends none, and each client then has a text of its own."""
        reply = Reply("No results for 'x' under /srv.", {"nothing": nothing})
        running = _serving("search_code", lambda arguments: reply)
        try:
            found = _source(running).search("x", 5, "plain")
        finally:
            running.close()
        assert (found.text, found.nothing, found.typing) == ("", None, False)

    def test_a_reason_keeps_its_two_texts_alone(self) -> None:
        sent = {"text": "None.", "step": 3, "path": "/srv/secret"}
        reply = Reply("No results for 'x' under /srv.", {"nothing": sent})
        running = _serving("search_code", lambda arguments: reply)
        try:
            found = _source(running).search("x", 5, "plain")
        finally:
            running.close()
        assert found.nothing == {"text": "None.", "step": ""}

    def test_a_half_typed_word_travels_beside_the_results(self) -> None:
        line = "a.md:1-2  section  A"
        assert self._found({"results": [line], "typing": True}).typing
        assert not self._found({"results": [line], "typing": "yes"}).typing

    def test_a_result_that_quotes_the_marker_is_kept(self) -> None:
        line = "notes.md:1-2  section  No results for 'x' under review"
        running = _serving("search_code", lambda arguments: line)
        try:
            assert _source(running).search("x", 5, "plain") == Found(line)
        finally:
            running.close()

    def test_each_result_travels_as_data_too(self, served: Running) -> None:
        """The client dropped what the server sent beside the text."""
        found = _source(served).search("exposure", 5, "plain")
        assert found.results == (found.text,)
        assert found.note is None
        assert found.entries is not None
        (entry,) = found.entries
        assert entry["path"] == "exposure.md"
        assert (entry["location"]["start"], entry["location"]["end"]) == (1, 3)
        assert entry["symbol"] == "Exposure"
        assert entry["url"].startswith("https://docs.example.invalid/tree/")

    ENTRY = {
        "path": "a.md",
        "type": "doc",
        "location": {"start": 1, "end": 2},
        "kind": "section",
        "symbol": "A",
        "url": "",
        "score": 1,
        "summary": "A",
    }

    def _found(self, meta: dict) -> Found:
        line = "a.md:1-2  section  A"
        running = _serving("search_code", lambda arguments: Reply(line, meta))
        try:
            return _source(running).search("x", 5, "plain")
        finally:
            running.close()

    def test_an_entry_keeps_only_the_fields_of_a_result(self) -> None:
        """An editor opens the file that ``copy`` names, on this machine."""
        sent = self.ENTRY | {"copy": "/etc/passwd", "url": "file:///x", "name": 3}
        meta = {"results": ["a.md:1-2  section  A"], "entries": [sent], "note": "n"}
        found = self._found(meta)
        assert found.entries == (self.ENTRY | {"name": None},)
        assert found.note == "n"

    @pytest.mark.parametrize(
        ("lines", "kept"),
        [([40, 52], True), ([40], False), ("40", False), ([True, 52], False)],
        ids=["two", "one", "text", "bool"],
    )
    def test_the_lines_beside_a_place_travel(self, lines, kept: bool) -> None:
        """An editor opens a page or a slide of a server by them."""
        meta = {
            "results": ["a.md:1-2  section  A"],
            "entries": [self.ENTRY | {"lines": lines}],
        }
        more = {"lines": lines} if kept else {}
        assert self._found(meta).entries == (self.ENTRY | {"name": None} | more,)

    @pytest.mark.parametrize(
        "entries",
        [None, "x", [], [ENTRY, ENTRY], ["x"], [ENTRY | {"path": 3}], [{}]],
        ids=["none", "text", "few", "many", "item", "type", "empty"],
    )
    def test_entries_in_another_shape_are_dropped(self, entries) -> None:
        line = "a.md:1-2  section  A"
        found = self._found({"results": [line], "entries": entries, "note": 5})
        assert found == Found(line, (line,))

    @pytest.mark.parametrize("results", [None, "x", [3]])
    def test_results_in_another_shape_leave_the_text(self, results) -> None:
        meta = {"results": results, "entries": [self.ENTRY]}
        assert self._found(meta) == Found("a.md:1-2  section  A")

    def test_only_the_filters_that_are_set_travel(self, served: Running) -> None:
        source = _source(served)
        source.search("exposure", 5, "plain")
        assert _arguments(served) == {
            "query": "exposure",
            "limit": 5,
            "format": "plain",
        }
        source.search("exposure", 5, "plain", lang=["markdown"], type=["doc"])
        assert _arguments(served) == {
            "query": "exposure",
            "limit": 5,
            "format": "plain",
            "lang": ["markdown"],
            "type": ["doc"],
        }

    def test_under_travels(self) -> None:
        running = _serving("search_code", lambda arguments: "a.md:1-2  section  A")
        try:
            _source(running).search("x", 5, "plain", under="docs")
            assert _arguments(running)["under"] == "docs"
        finally:
            running.close()


class TestSources:
    def test_a_chunk_arrives_with_its_text_and_score(self, served: Running) -> None:
        found = _source(served).sources("exposure", 5)
        (entry,) = found.chunks
        assert entry.chunk.path == Path("exposure.md")
        assert (entry.chunk.kind, entry.chunk.language) == ("document", "markdown")
        assert entry.chunk.symbol == "Exposure"
        assert (entry.chunk.start_line, entry.chunk.end_line) == (1, 3)
        assert "The Auto Exposure (AE) block runs before the gain." in entry.text
        assert isinstance(entry.score, float)

    def test_the_chunk_itself_holds_no_text(self, served: Running) -> None:
        (entry,) = _source(served).sources("exposure", 5).chunks
        assert entry.chunk.text == ""

    def test_a_term_arrives_with_the_chunk_that_spells_it_out(
        self, served: Running
    ) -> None:
        found = _source(served).sources("exposure", 5)
        (term,) = found.terms
        assert (term.short, term.meaning) == ("AE", "Auto Exposure")
        assert term.chunk == found.chunks[0].chunk

    def test_the_link_and_the_type_are_those_of_the_server(
        self, served: Running
    ) -> None:
        source = _source(served)
        (entry,) = source.sources("exposure", 5).chunks
        assert source.link(entry.chunk) == (
            "https://docs.example.invalid/tree/exposure.md#L1-3"
        )
        assert source.kind_of(entry.chunk) == "doc"

    def test_a_chunk_the_server_never_sent_has_no_link_and_no_type(
        self, served: Running
    ) -> None:
        source = _source(served)
        (entry,) = source.sources("exposure", 5).chunks
        other = replace(entry.chunk, path=Path("other.md"))
        assert source.link(other) == ""
        assert source.kind_of(other) == ""

    def test_the_filters_travel(self, served: Running) -> None:
        _source(served).sources("exposure", 7, lang=["markdown"], under=".")
        assert _arguments(served) == {
            "query": "exposure",
            "limit": 7,
            "lang": ["markdown"],
            "under": ".",
        }

    def test_the_excerpts_arrive_with_their_text(self) -> None:
        """A server can send more than the call asked for, or none at all."""
        entry = {
            "path": "gen/map.inc",
            "type": "code",
            "location": {"kind": "lines", "start": 3, "end": 9},
            "kind": "lines",
            "language": "",
            "symbol": "PUMP_MAX",
            "url": "",
            "score": 0.0,
            "text": "PUMP_MAX 40",
        }
        reply = json.dumps({"sources": [], "terms": [], "excerpts": [entry] * 3})
        running = _serving("sources", lambda arguments: reply)
        try:
            source = _source(running)
            found = source.sources("PUMP_MAX", 5, excerpts=2)
            assert _arguments(running) == {
                "query": "PUMP_MAX",
                "limit": 5,
                "excerpts": 2,
            }
            assert [e.text for e in found.excerpts] == ["PUMP_MAX 40"] * 2
            chunk = found.excerpts[0].chunk
            assert (chunk.path, chunk.symbol) == (Path("gen/map.inc"), "PUMP_MAX")
            assert source.kind_of(chunk) == "code"
            assert source.sources("PUMP_MAX", 5).excerpts == ()
        finally:
            running.close()

    @pytest.mark.parametrize("more", ["", ', "excerpts": null'])
    def test_an_older_server_sends_no_excerpt(self, more: str) -> None:
        reply = f'{{"sources": [], "terms": []{more}}}'
        running = _serving("sources", lambda _: reply)
        try:
            assert _source(running).sources("PUMP_MAX", 5, excerpts=2).excerpts == ()
        finally:
            running.close()

    def test_a_server_that_reads_no_label_gets_no_call(self) -> None:
        """A server of 0.14.1 ignores a label and returns results it did not narrow."""
        for tool in ("search_code", "sources", "list_chunks"):
            running = _serving(tool, lambda arguments: "a.md:1-2  section  A")
            try:
                source = _source(running)
                with pytest.raises(ChunkSourceError, match=f"filter {tool} by label"):
                    if tool == "search_code":
                        source.search("x", 5, "plain", label=["hwe"])
                    elif tool == "sources":
                        source.sources("x", 5, label=["hwe"])
                    else:
                        source.read(tool, {"label": ["hwe"]})
                methods = [json.loads(line)["method"] for line in running.calls]
            finally:
                running.close()
            assert "tools/call" not in methods

    # What each tool of 0.34.0 lists for the argument ``label``.
    OLDER: ClassVar = {
        "type": "object",
        "properties": {
            "label": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Return results only from sources with these labels.",
            }
        },
    }

    @pytest.mark.parametrize(
        "tool", ["search_code", "sources", "list_chunks", "list", "about"]
    )
    def test_an_older_server_gets_no_label_to_leave_out(self, tool: str) -> None:
        """It read "-old" as the name of a label, and found nothing, with no error."""

        def ask(label: list[str]) -> None:
            if tool == "search_code":
                source.search("x", 5, "plain", label=label)
            elif tool == "sources":
                source.sources("x", 5, label=label)
            else:
                source.read(tool, {"label": label})

        reply = '{"sources": [], "terms": []}'
        running = Running([Tool(tool, "Answer.", self.OLDER, lambda _given: reply)])
        try:
            source = _source(running)
            for label in (["-old"], ["board", "specs,-old"]):
                with pytest.raises(SourceTooOld, match="cannot leave out a label. Upd"):
                    ask(label)
            assert "tools/call" not in [
                json.loads(line)["method"] for line in running.calls
            ]
            ask(["board"])
            assert _arguments(running)["label"] == ["board"]
        finally:
            running.close()

    @pytest.mark.parametrize("tool", ["search_code", "sources", "list_chunks", "list"])
    def test_a_sign_with_no_label_does_not_travel(
        self, served: Running, tool: str
    ) -> None:
        """An older server takes it for a name. One listing refused it instead."""

        def ask(label: list[str]) -> dict:
            if tool == "search_code":
                source.search("exposure", 5, "plain", label=label)
            elif tool == "sources":
                source.sources("exposure", 5, label=label)
            else:
                source.read(tool, {"label": label, "kind": "types"})
            return _arguments(served)

        source = _source(served)
        assert "label" not in ask(["-", " - "])
        assert ask(["board, -", "-"])["label"] == ["board"]

    def test_an_item_of_another_type_is_for_the_server_to_judge(
        self, served: Running
    ) -> None:
        """An agent can give a number, and the check of the sign read it as a text."""
        _source(served).read("list_chunks", {"label": [3]})
        assert _arguments(served)["label"] == [3]

    @pytest.mark.parametrize("tool", ["search_code", "sources", "list_chunks", "list"])
    def test_a_server_of_this_release_gets_it(self, served: Running, tool: str) -> None:
        source = _source(served)
        if tool == "search_code":
            assert source.search("exposure", 5, "plain", label=["-old"]).text
        elif tool == "sources":
            assert source.sources("exposure", 5, label=["-old"]).chunks
        else:
            assert source.read(tool, {"label": ["-old"], "kind": "types"})
        assert _arguments(served)["label"] == ["-old"]

    def test_no_label_asks_for_no_tool_list(self, served: Running) -> None:
        _source(served).search("exposure", 5, "plain", type=["doc"])
        assert json.loads(served.calls[-1])["method"] == "tools/call"
        methods = [json.loads(line)["method"] for line in served.calls[-3:]]
        assert "tools/list" not in methods

    def test_the_labels_travel(self, served: Running) -> None:
        _source(served).sources("exposure", 7, label=["hwe,sys", "specs"])
        assert _arguments(served) == {
            "query": "exposure",
            "limit": 7,
            "label": ["hwe,sys", "specs"],
        }

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("lang", ["cpp"]),
            ("under", "docs"),
            ("type", ["doc"]),
            ("label", ["hwe"]),
            ("query", "docs"),
        ],
    )
    def test_an_older_about_gets_no_filter(self, name: str, value: object) -> None:
        """It ignores each one, and gives counts that it did not narrow."""
        running = _serving("about", lambda arguments: '{"about": "x"}')
        try:
            source = _source(running)
            with pytest.raises(SourceTooOld, match=f"filter about by {name}"):
                source.read("about", {name: value})
            assert source.read("about", {}) == '{"about": "x"}'
            sent = [json.loads(line) for line in running.calls]
        finally:
            running.close()
        calls = [line["params"] for line in sent if line["method"] == "tools/call"]
        assert calls == [{"name": "about", "arguments": {}}]

    def test_the_filters_of_about_travel(self, served: Running) -> None:
        given = {"type": ["doc"], "under": "docs"}
        _source(served).read("about", given)
        assert _arguments(served) == given

    def test_a_chunk_with_no_symbol_keeps_none(self) -> None:
        reply = {
            "sources": [
                {
                    "path": "a.yaml",
                    "type": "config",
                    "location": {"kind": "lines", "start": 2, "end": 4},
                    "kind": "document",
                    "symbol": None,
                    "language": "yaml",
                    "url": "",
                    "score": 0.5,
                    "text": "key: value",
                }
            ],
            "terms": [],
        }
        running = _serving("sources", lambda arguments: json.dumps(reply))
        try:
            (entry,) = _source(running).sources("key", 5).chunks
            assert entry.chunk.symbol is None
        finally:
            running.close()

    @pytest.mark.parametrize(
        ("given", "kept"),
        [
            (
                "https://docs.example.com/a.md#L1-3",
                "https://docs.example.com/a.md#L1-3",
            ),
            ("HTTP://docs.example.com/a.md", "HTTP://docs.example.com/a.md"),
            ("file:///srv/tree/a.md#L1-3", ""),
            ("file://term://ls", ""),
            ("term://ls", ""),
            ("man://ls", ""),
            ("scp://host/x", ""),
            ("javascript:alert(1)", ""),
            ("", ""),
        ],
    )
    def test_a_link_that_is_no_web_address_is_dropped(
        self, given: str, kept: str
    ) -> None:
        reply = {
            "sources": [
                {
                    "path": "a.md",
                    "type": "doc",
                    "location": {"kind": "lines", "start": 1, "end": 3},
                    "kind": "section",
                    "symbol": "A",
                    "language": "markdown",
                    "url": given,
                    "score": 0.5,
                    "text": "text",
                }
            ],
            "terms": [],
        }
        running = _serving("sources", lambda arguments: json.dumps(reply))
        try:
            source = _source(running)
            (entry,) = source.sources("key", 5).chunks
            assert source.link(entry.chunk) == kept
        finally:
            running.close()

    def test_a_slide_keeps_its_place_and_its_lines(self) -> None:
        from ish.domain.location import SlideRange

        reply = {
            "sources": [
                {
                    "path": "deck.pptx",
                    "type": "doc",
                    "location": {"kind": "slide", "start": 2, "end": 2},
                    "lines": [7, 9],
                    "kind": "slide",
                    "symbol": "Clock",
                    "language": "pptx",
                    "url": "",
                    "score": 0.5,
                    "text": "Clock tree",
                }
            ],
            "terms": [],
        }
        running = _serving("sources", lambda arguments: json.dumps(reply))
        try:
            (entry,) = _source(running).sources("clock", 5).chunks
            assert entry.chunk.location == SlideRange(2, 2)
            assert (entry.chunk.start_line, entry.chunk.end_line) == (7, 9)
        finally:
            running.close()


class TestAReplyThatNestsTooDeep:
    def test_the_error_is_the_one_of_a_shape_ish_cannot_read(self) -> None:
        running = _serving("sources", lambda arguments: "[" * 200_000)
        try:
            with pytest.raises(ChunkSourceError, match="in a shape this ish cannot"):
                _source(running).sources("key", 5)
        finally:
            running.close()


class TestTheNoteOfAPartialAnswer:
    """A server whose tree has no index sends the text of a partial answer."""

    @pytest.mark.parametrize(
        ("reply", "note"),
        [
            (
                {"sources": [], "terms": [], "note": "beside the tree"},
                "beside the tree",
            ),
            # A server of an older release sends no note.
            ({"sources": [], "terms": []}, None),
        ],
    )
    def test_the_note_reaches_the_sources(self, reply, note) -> None:
        running = _serving("sources", lambda arguments: json.dumps(reply))
        try:
            assert _source(running).sources("clock", 5).note == note
        finally:
            running.close()


class TestServerWithoutTheTool:
    """An older server has no sources tool, and the client says what to do."""

    def test_the_error_tells_the_user_to_update_the_server(self) -> None:
        running = _serving("search_code", lambda arguments: "")
        try:
            source = _source(running)
            with pytest.raises(ChunkSourceError) as failure:
                source.sources("exposure", 5)
            assert str(failure.value) == (
                f"{source.host} has no sources tool. Update ish on the server."
            )
        finally:
            running.close()

    def test_another_failure_of_the_tool_keeps_its_message(self) -> None:
        def refuse(arguments: dict) -> str:
            raise ValueError("'limit' must be from 1 to 200.")

        running = _serving("sources", refuse)
        try:
            with pytest.raises(ChunkSourceError, match="from 1 to 200"):
                _source(running).sources("exposure", 500)
        finally:
            running.close()


class TestServerWithoutTheListTool:
    """A server older than the list tool says so, and names what to do."""

    def test_the_error_tells_the_user_to_update_the_server(self) -> None:
        running = _serving("search_code", lambda arguments: "")
        try:
            source = _source(running)
            with pytest.raises(ChunkSourceError) as failure:
                source.read("list", {"kind": "types"})
            assert str(failure.value) == (
                f"{source.host} has no list tool. Update ish on the server."
            )
        finally:
            running.close()

    def test_a_server_older_than_grep_says_so_too(self) -> None:
        running = _serving("search_code", lambda arguments: "")
        try:
            source = _source(running)
            with pytest.raises(ChunkSourceError, match="has no grep tool. Update ish"):
                source.read("grep", {"text": "PUMP_MAX"})
        finally:
            running.close()

    def test_another_failure_of_the_tool_keeps_its_message(self) -> None:
        def refuse(arguments: dict) -> str:
            raise ValueError("Cannot list 'files'.")

        running = _serving("list", refuse)
        try:
            with pytest.raises(ChunkSourceError, match="Cannot list 'files'"):
                _source(running).read("list", {"kind": "files"})
        finally:
            running.close()


# One entry of a reply of the sources tool.
SOURCE = {
    "path": "a.md",
    "kind": "section",
    "language": "markdown",
    "symbol": None,
    "lines": [1, 2],
    "location": {"start": 1, "end": 2},
    "url": "",
    "type": "doc",
    "score": 0.5,
    "text": "A",
}


class TestUnreadableAnswer:
    @pytest.mark.parametrize(
        "answer",
        [
            "not json",
            "[]",
            json.dumps({"sources": []}),
            json.dumps({"sources": [{"path": "a.md"}], "terms": []}),
            json.dumps({"sources": [], "terms": [{"term": "AE"}]}),
            json.dumps({"sources": 3, "terms": []}),
            json.dumps({"sources": [SOURCE | {"location": "12"}], "terms": []}),
            json.dumps({"sources": [SOURCE | {"score": 10**400}], "terms": []}),
        ],
    )
    def test_an_answer_in_another_shape_names_the_host(self, answer: str) -> None:
        running = _serving("sources", lambda arguments: answer)
        try:
            source = _source(running)
            with pytest.raises(ChunkSourceError) as failure:
                source.sources("exposure", 5)
            assert source.host in str(failure.value)
            assert "same ish release" in str(failure.value)
        finally:
            running.close()


class TestRead:
    def test_each_tool_that_reads_answers_from_the_server(
        self, served: Running
    ) -> None:
        source = _source(served)
        assert "exposure.md:1-3" in source.read("list_chunks", {})
        assert "  chunks   : 1" in source.read("index_status", {})
        assert (
            json.loads(source.read("complete_filter", {"query": "ty"}))["text"]
            == "type:"
        )
        assert _arguments(served) == {"query": "ty"}

    def test_a_tool_that_changes_the_server_is_refused(self, served: Running) -> None:
        served.calls.clear()
        with pytest.raises(ChunkSourceError) as refused:
            _source(served).read("refresh_index", {})
        assert (
            str(refused.value) == "'refresh_index' is not a tool that reads the server."
        )
        assert served.calls == []


class TestTheCreditOfATextOfAServer:
    """A server gives the credit with a text, and an older one gives none."""

    ENTRY = {
        "path": "wiki/a.md",
        "type": "doc",
        "location": {"kind": "lines", "start": 1, "end": 2},
        "kind": "section",
        "symbol": "A",
        "language": "markdown",
        "url": "",
        "score": 0.5,
        "text": "Kick it.",
        "summary": "Kick it.",
    }

    def _asked(self, given: dict) -> tuple[str, dict]:
        """Return the credit of the page, and its entry of a search."""
        entry = self.ENTRY | given
        reply = json.dumps({"sources": [entry], "terms": []})
        found = Reply("one", {"results": ["one"], "entries": [entry]})
        running = Running(
            [
                Tool("sources", "Answer.", {"type": "object"}, lambda _a: reply),
                Tool("search_code", "Answer.", {"type": "object"}, lambda _a: found),
            ]
        )
        try:
            source = _source(running)
            source.sources("kick", 5)
            (listed,) = source.search("kick", 5, "text").entries or ()
            return source.credit_of(Path("wiki/a.md")), dict(listed)
        finally:
            running.close()

    def test_it_is_cleaned_as_a_credit_of_a_source_here(self) -> None:
        credit, entry = self._asked({"credit": "Wiki\n\x1b https://a:b@x.org/l"})
        assert credit == entry["credit"] == "Wiki \ufffd https://x.org/l"

    @pytest.mark.parametrize("given", [{}, {"credit": 7}, {"credit": ""}])
    def test_an_older_server_and_a_credit_that_is_no_text_give_none(
        self, given: dict
    ) -> None:
        credit, entry = self._asked(given)
        assert credit == ""
        assert "credit" not in entry


class TestTheWebPageOfAServer:
    """A server gives the page that is the original of a file, and an older one none."""

    PAGE = "https://wiki.example.com/pages/viewpage.action?pageId=12345"
    ENTRY: ClassVar = TestTheCreditOfATextOfAServer.ENTRY | {"url": PAGE}

    def _asked(self, given: dict) -> tuple[str, dict]:
        """Return the page of the result, and its entry of a search."""
        entry = self.ENTRY | given
        reply = json.dumps({"sources": [entry], "terms": []})
        found = Reply("one", {"results": ["one"], "entries": [entry]})
        running = Running(
            [
                Tool("sources", "Answer.", {"type": "object"}, lambda _a: reply),
                Tool("search_code", "Answer.", {"type": "object"}, lambda _a: found),
            ]
        )
        try:
            source = _source(running)
            (read,) = source.sources("kick", 5).chunks
            (listed,) = source.search("kick", 5, "text").entries or ()
            return source.page_of(read.chunk), dict(listed)
        finally:
            running.close()

    def test_it_comes_with_a_text_and_with_a_result(self) -> None:
        page, entry = self._asked({"page": self.PAGE})
        assert page == entry["page"] == self.PAGE

    @pytest.mark.parametrize("given", [{}, {"page": 7}, {"page": "calc:///x"}])
    def test_a_link_alone_and_another_scheme_give_none(self, given: dict) -> None:
        page, entry = self._asked(given)
        assert page == ""
        assert "page" not in entry
        assert entry["url"] == self.PAGE

    def test_each_result_of_a_file_keeps_its_own_page(self) -> None:
        """The address can name the lines, so one page of the path is not enough."""
        entries = [
            self.ENTRY
            | {
                "location": {"kind": "lines", "start": start, "end": start + 1},
                "page": f"{self.PAGE}#L{start}",
            }
            for start in (1, 5, 9)
        ]
        reply = json.dumps({"sources": entries, "terms": []})
        running = Running(
            [Tool("sources", "Answer.", {"type": "object"}, lambda _a: reply)]
        )
        try:
            source = _source(running)
            read = [entry.chunk for entry in source.sources("kick", 5).chunks]
            assert [source.page_of(chunk) for chunk in read] == [
                f"{self.PAGE}#L{start}" for start in (1, 5, 9)
            ]
            # The place alone decides, because a client can name no symbol.
            first = replace(read[0], symbol=None, kind="", language="")
            assert source.page_of(first) == f"{self.PAGE}#L1"
            # A place of a kept chat can have moved. The file has a page still.
            moved = replace(read[0], start_line=3)
            assert source.page_of(moved) == f"{self.PAGE}#L9"
            assert source.page_of(replace(moved, path=Path("other.md"))) == ""
        finally:
            running.close()
