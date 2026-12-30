"""Test that no label to leave out goes to a server that takes it for a name.

A server of 0.34.0 or before reads "-old" as the name of a label. It then finds
nothing, and says nothing of it. Each way to such a server refuses the label
with one line, and a plain label still travels.
"""

import json
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

import pytest

from ish import bootstrap
from ish.application.answer import Answer
from ish.application.ports.chunk_source import SourceTooOld
from ish.interfaces.conversation import Conversation
from ish.interfaces.mcp.remote import RemoteTools
from ish.interfaces.protocol import Reply, Tool
from ish.interfaces.python.remote import RemoteIsh
from ish.settings import MCP_TOKEN_ENV_VAR, Settings
from tests.unit.interfaces.mcp.test_mcp_http import TOKEN, Running
from tests.unit.interfaces.python.test_remote import Model

REFUSAL = r"cannot leave out a label\. Update ish on the server\."

# The labels of each file of the server.
FILES = {"a.md": {"plain", "board"}, "b.md": {"plain", "old"}, "c.md": {"plain"}}


def kept(arguments: Mapping[str, Any]) -> list[str]:
    """Return the files that a server of 0.34.0 finds.

    It takes each word of a group for the name of a label, also a "-".
    """
    typed = re.findall(r"(?:^|\s)label:(\S+)", arguments.get("query") or "")
    groups = [
        {word.strip() for word in group.split(",") if word.strip()}
        for group in (*(arguments.get("label") or ()), *typed)
    ]
    return [
        name
        for name, held in FILES.items()
        if all(group & held for group in groups if group)
    ]


def _search(arguments: Mapping[str, Any]) -> Reply:
    found = [f"{name}:1-2  section  A" for name in kept(arguments)]
    query = arguments["query"]
    nothing = f"No results for {query!r} under /srv."
    return Reply("\n".join(found) or nothing, {"results": found})


def _sources(arguments: Mapping[str, Any]) -> str:
    entry = {
        "location": {"kind": "lines", "start": 1, "end": 2},
        "symbol": "A",
        "kind": "section",
        "language": "markdown",
        "type": "doc",
        "url": "",
        "score": 0.5,
    }
    found = [
        {**entry, "path": name, "text": f"The valve of {name} opens first."}
        for name in kept(arguments)
    ]
    return json.dumps({"sources": found, "terms": []})


def _list_chunks(arguments: Mapping[str, Any]) -> str:
    return "\n".join(f"{name}:1-2  section  A" for name in kept(arguments))


def _listing(arguments: Mapping[str, Any]) -> str:
    return json.dumps({"entries": [{"name": "doc", "chunks": len(kept(arguments))}]})


def _about(arguments: Mapping[str, Any]) -> str:
    count = len(kept({"label": arguments.get("label")}))
    return json.dumps({"about": "", "chunks": count, "types": {"doc": count}})


HANDLERS: dict[str, Callable[[Mapping[str, Any]], str]] = {
    "search_code": _search,
    "sources": _sources,
    "list_chunks": _list_chunks,
    "list": _listing,
    "about": _about,
}

# What each tool of ish 0.34.0 lists for a label, with no example.
OLDER = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "lang": {"type": "array", "items": {"type": "string"}},
        "under": {"type": "string"},
        "type": {"type": "array", "items": {"type": "string"}},
        "label": {"type": "array", "items": {"type": "string"}},
    },
}


@pytest.fixture()
def older(monkeypatch: pytest.MonkeyPatch) -> Iterator[Running]:
    made = Running(
        [Tool(name, "Answer.", OLDER, handler) for name, handler in HANDLERS.items()]
    )
    monkeypatch.setenv(MCP_TOKEN_ENV_VAR, TOKEN)
    monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: Model())
    monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
    yield made
    made.close()


def called(running: Running) -> list[str]:
    """Return each tool that the server answered."""
    sent = [json.loads(line) for line in running.calls]
    return [m["params"]["name"] for m in sent if m["method"] == "tools/call"]


def settings_of(running: Running) -> Settings:
    return Settings(remote=f"{running.url}/mcp")


Use = Callable[[RemoteIsh, str], object]
USES: dict[str, Use] = {
    "search": lambda remote, label: remote.search("x", label=[label]),
    "search-query": lambda remote, label: remote.search(f"x label:{label}"),
    "picker": lambda remote, label: remote.find(f"x label:{label}"),
    "ask": lambda remote, label: remote.ask("why", label=["plain", label]),
    "ask-query": lambda remote, label: remote.ask(f"why label:{label}"),
    "list": lambda remote, label: remote.listing("types", label=[label]),
    "chunks": lambda remote, label: remote.read("list_chunks", {"label": [label]}),
}


@pytest.mark.parametrize("use", USES.values(), ids=USES)
def test_a_session_refuses_the_label(older: Running, use: Use) -> None:
    remote = RemoteIsh(settings_of(older))
    for label in ("-old", "board,-old"):
        with pytest.raises(SourceTooOld, match=REFUSAL):
            use(remote, label)
    assert called(older) == []
    use(remote, "board")
    assert len(called(older)) == 1


@pytest.mark.parametrize("line", ["label:-old", "docs label:-old"])
def test_a_question_about_the_tree_refuses_it(older: Running, line: str) -> None:
    remote = RemoteIsh(settings_of(older))
    for ask in (remote.about, remote.described):
        with pytest.raises(SourceTooOld, match=REFUSAL):
            ask(line)


def test_a_chat_refuses_it_and_takes_the_label_away_again(older: Running) -> None:
    conversation = Conversation(RemoteIsh(settings_of(older)))
    conversation.steer("/label", "-old")
    with pytest.raises(SourceTooOld, match=REFUSAL):
        conversation.chat.ask("why")
    conversation.steer("/label", "board")
    conversation.chat.ask("why")
    assert called(older) == ["sources"]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("search", {"query": "x", "label": ["-old"]}),
        ("search", {"query": "x label:-old"}),
        ("ask", {"question": "why", "label": ["-old"]}),
        ("ask", {"question": "why label:-old"}),
        ("chat", {"question": "why", "label": ["-old"]}),
        ("listing", {"kind": "types", "label": ["-old"]}),
        ("list_chunks", {"label": ["-old"]}),
        ("about_tool", {"label": ["-old"]}),
        ("about_tool", {"query": "label:-old"}),
    ],
)
def test_the_tools_for_an_agent_refuse_it(
    older: Running, tool: str, arguments: dict[str, Any]
) -> None:
    tools = RemoteTools(settings_of(older))
    with pytest.raises(SourceTooOld, match=REFUSAL):
        getattr(tools, tool)(arguments)


def _count(reply: Any) -> int:
    """Return how many files *reply* of one of ``USES`` or of ``about`` holds."""
    if isinstance(reply, dict):
        return reply["chunks"]
    if isinstance(reply, Answer):
        return len(reply.sources)
    if isinstance(reply, list):
        return len(reply)
    if reply.startswith("{"):
        return json.loads(reply)["entries"][0]["chunks"]
    return sum(line.count("  section  ") for line in reply.splitlines())


COUNTED = USES | {
    "about": lambda remote, label: remote.about(label=[label]),
    "about-query": lambda remote, label: remote.about(f"label:{label}"),
}


@pytest.mark.parametrize("use", COUNTED.values(), ids=COUNTED)
def test_a_half_typed_label_narrows_nothing(older: Running, use: Use) -> None:
    """The server took the "-" for a name, and each reply was empty, with no error."""
    remote = RemoteIsh(settings_of(older))
    counts = [_count(use(remote, label)) for label in ("board", "board,-", "-")]
    assert counts == [1, 1, len(FILES)]


@pytest.mark.parametrize(
    ("query", "typing"),
    [
        ("valve label:-", True),
        ("valve label:board,-", True),
        ("valve label:- ", False),
        ("label:- valve", False),
        ("valve label:board", False),
    ],
)
def test_the_client_says_that_the_word_is_half_typed(
    older: Running, query: str, typing: bool
) -> None:
    """An editor that searches while a person types then keeps its list.

    The words that go to the server hold no such word, so it cannot tell.
    """
    found = RemoteIsh(settings_of(older)).results(query)
    assert found.typing is typing
    assert len(found.results) == (1 if "board" in query else len(FILES))
    reply = RemoteTools(settings_of(older)).search({"query": query})
    assert isinstance(reply, Reply)
    assert reply.meta.get("typing", False) is typing


def test_a_query_of_a_half_typed_label_alone_goes_as_it_is(older: Running) -> None:
    """An empty query gets an error that says nothing of the filter."""
    RemoteIsh(settings_of(older)).search("label:-")
    sent = [json.loads(line) for line in older.calls][-1]
    assert sent["params"]["arguments"]["query"] == "label:-"
