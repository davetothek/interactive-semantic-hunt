"""Test that each front end names a label to leave out that no file has.

Such a label leaves out nothing, so the files that a person did not want stay
in the results. The results alone do not show the mistake.
"""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.ports.language_model import Query
from ish.interfaces.cli import run
from ish.interfaces.conversation import Conversation
from ish.interfaces.mcp.remote import RemoteTools
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.protocol import Reply
from ish.interfaces.python.api import Ish
from ish.interfaces.python.remote import RemoteIsh
from ish.settings import (
    MCP_TOKEN_ENV_VAR,
    Settings,
    load_settings,
    user_config_path,
)
from tests.paused_refresh import StubEmbedder
from tests.unit.interfaces.mcp.test_mcp_http import TOKEN, Running
from tests.unit.interfaces.python.test_remote import Model

SAID = "No label has the name draft."
WRONG = "valve label:-draft"

# A query, and what a front end says beside its results.
SAYS = [
    (WRONG, SAID),
    ("valve label:-OLD", "No label has the name OLD."),
    ("valve label:board,-draft,-old", SAID),
    ("valve label:-old", None),
    ("valve label:-", None),
    ("valve", None),
]


class Writer(Model):
    """A model that searches for each later question of a chat as it is."""

    def query(self, question: str, history: str) -> Query:
        return Query(question)


@pytest.fixture()
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An indexed tree with a file of the label board and one of the label old."""
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: StubEmbedder())
    monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: Writer())
    monkeypatch.setattr(bootstrap, "build_reranker", lambda s: None)
    root = tmp_path / "manual"
    for name in ("board", "old"):
        (root / name).mkdir(parents=True)
        (root / name / "a.md").write_text(f"# Valve {name}\n\nThe valve of {name}.\n")
    (root / ".ish").mkdir()
    (root / ".ish" / "config.toml").write_text(
        'git = false\npath_labels = ["board=board/**", "old=old/**"]\n'
    )
    with Ish(root) as ish:
        assert ish.index() == 2
    monkeypatch.chdir(root)
    return root


@pytest.fixture()
def tools(tree: Path) -> Iterator[IshTools]:
    made = IshTools(load_settings(start=tree), tree)
    yield made
    made.close()


@pytest.mark.parametrize(("query", "said"), SAYS)
def test_the_reply_for_an_agent_and_an_editor(
    tools: IshTools, query: str, said: str | None
) -> None:
    reply = tools.search_code({"query": query})
    assert reply.meta["results"]
    assert reply.meta.get("note") == said
    assert (reply.splitlines()[-1] == said) == (said is not None)
    assert json.loads(tools.sources({"query": query})).get("note") == said


def test_a_label_of_the_argument_is_named_too(tools: IshTools) -> None:
    assert tools.search_code({"query": "valve", "label": ["-draft"]}).meta["note"]
    told = json.loads(tools.ask({"question": "which valve", "label": ["-draft"]}))
    assert told["note"] == SAID


def test_an_empty_list_has_its_own_reason(tools: IshTools) -> None:
    """A label that removes no file is no reason for it."""
    meta = tools.search_code({"query": "valve lang:python label:-draft"}).meta
    assert "note" not in meta
    assert meta["nothing"]["text"].startswith("No results for valve with lang:python")


def test_a_name_half_typed_is_not_wrong_yet(tools: IshTools) -> None:
    """An editor searches while a person types, and showed the note for each key.

    An agent types nothing, so its text still names the label.
    """
    reply = tools.search_code({"query": "valve label:-ol"})
    assert reply.meta["typing"] is True
    assert "note" not in reply.meta
    assert reply.splitlines()[-1] == "No label has the name ol."


def test_the_note_of_the_index_stays_while_a_person_types(
    tools: IshTools, monkeypatch
) -> None:
    monkeypatch.setattr(Ish, "refreshing", True)
    before = tools.search_code({"query": "valve"}).meta["note"]
    reply = tools.search_code({"query": "valve label:-ol"})
    assert reply.meta["note"] == before
    assert reply.splitlines()[-1] == f"{before} No label has the name ol."


def test_the_line_warns_on_stderr(tree: Path, capsys, caplog) -> None:
    assert run(["search", WRONG, "--format", "grep"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 2
    assert [r.message for r in caplog.records if r.levelname == "WARNING"] == [SAID]


def test_the_line_of_a_search_with_no_result_does_not(tree: Path, caplog) -> None:
    assert run(["search", f"{WRONG} lang:python"]) == 0
    assert SAID not in [record.message for record in caplog.records]


def test_a_chat_shows_it_beside_each_answer(tree: Path) -> None:
    with Ish(tree) as ish:
        conversation = Conversation(ish)
        assert conversation.chat.ask("which valve").note is None
        assert conversation.chat.ask("which label:-draft valve").note == SAID
        conversation.steer("/label", "-draft")
        assert conversation.chat.ask("which valve").note == SAID
        # The full answer reads the same chunks, and names the label once.
        assert conversation.chat.more().note == SAID


def test_an_answer_keeps_the_note_of_the_index_too(tree: Path, monkeypatch) -> None:
    with Ish(tree) as ish:
        monkeypatch.setattr(Ish, "refreshing", True)
        before = Conversation(ish).chat.ask("which valve").note
        assert before
        note = Conversation(ish).chat.ask(WRONG).note
    assert note == f"{before} {SAID}"


def test_the_client_of_a_server_gets_it(tree: Path, monkeypatch) -> None:
    served = IshTools(load_settings(start=tree), tree, over_http=True)
    running = Running(served.tools())
    monkeypatch.setenv(MCP_TOKEN_ENV_VAR, TOKEN)
    try:
        settings = Settings(remote=f"{running.url}/mcp")
        reply = RemoteTools(settings).search({"query": WRONG})
        assert isinstance(reply, Reply)
        assert reply.meta["note"] == SAID
        answer = RemoteIsh(settings).ask(WRONG)
        # The note tells of the filter, and the answer still reads all there is.
        assert (answer.note, answer.complete) == (SAID, True)
    finally:
        running.close()
        served.close()


def _of_the_user(text: str) -> None:
    """Write *text* to the config file of the user."""
    file = user_config_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)


@pytest.mark.parametrize(
    ("query", "said"),
    [("valve", None), ("valve label:-old", None), (WRONG, SAID)],
)
def test_a_label_of_the_user_file_is_not_wrong(
    tree: Path, query: str, said: str | None
) -> None:
    """The file is for every tree, and most trees do not have each of its labels.

    Each search of such a tree gave the line.
    """
    _of_the_user('label = ["-personal"]\n')
    with Ish(tree) as ish:
        assert ish.settings.label == ("-personal",)
        assert ish.beside_results(query) == said


def test_the_same_label_is_wrong_when_a_person_types_it(tree: Path) -> None:
    _of_the_user('label = ["-draft"]\n')
    with Ish(tree) as ish:
        assert ish.beside_results("valve") is None
        assert ish.beside_results(WRONG) == SAID
        assert ish.beside_results("valve", label=["-draft"]) == SAID


def test_a_label_of_the_file_of_the_tree_is_wrong(tree: Path) -> None:
    """The person who wrote it meant a label of this tree."""
    file = tree / ".ish" / "config.toml"
    file.write_text(f'{file.read_text()}label = ["-draft"]\n')
    with Ish(tree) as ish:
        assert ish.beside_results("valve") == SAID


def test_a_user_file_that_broke_takes_no_search_away(tree: Path) -> None:
    with Ish(tree) as ish:
        assert ish.search("valve")
        _of_the_user("label = [\n")
        assert ish.beside_results(WRONG) == SAID
