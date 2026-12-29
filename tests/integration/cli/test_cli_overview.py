"""Ask the CLI what a whole tree does, and read what a person reads.

One tree is a server of three named sources, over HTTP, and the other is
a repository with no named source. A fake model writes one sentence of
each front page. The table above it is the work of ish.
"""

import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters import file_source
from ish.adapters.language_model import _grounded
from ish.application.ports.language_model import (
    STATED,
    Block,
    Passage,
    Quote,
    Reply,
    Verdicts,
)
from ish.interfaces.cli import remote
from ish.interfaces.cli.main import main
from ish.interfaces.mcp import server as server_module
from ish.settings import MCP_TOKEN_ENV_VAR, REMOTE_ENV_VAR, Settings
from tests.config_files import of_the_user
from tests.integration.cli.conftest import Served
from tests.integration.cli.test_cli_ask import FLAGS, FakeEmbedder
from tests.unit.application.fake_source import FakeSource
from tests.unit.interfaces.mcp.test_mcp_http import TOKEN, Running

QUESTION = "What does this tree do?"
AS_A_TERMINAL = ["--render", "--color", "never"]

SOURCES = {
    "ish-wiki": {
        "Home.md": "# Wiki\n\nThe wiki explains how the team works.\n",
        "releases.md": "# Releases\n\nA release takes one day.\n",
    },
    "docs": {
        "README.md": "# Docs\n\nThe docs specify each block of the board.\n",
        "boot/boot.md": "# Boot\n\nThe board starts in 40 ms.\n",
        "boot/reset.md": "# Reset\n\nThe watchdog resets the board.\n",
    },
    "firmware": {
        "README.md": "# Firmware\n\nThe firmware runs on the board.\n",
        "src/boot.py": "def boot():\n    pass\n\n\ndef reset():\n    pass\n",
    },
}


# One source of the three says at its top what it is for. The page of
# another one is below its top, where it describes one folder.
ONE_PAGE = {
    "ish-wiki": {"releases.md": "# Releases\n\nA release takes one day.\n"},
    "docs": {
        "boot/README.md": "# Boot\n\nThe board starts in 40 ms.\n",
        "boot/reset.md": "# Reset\n\nThe watchdog resets the board.\n",
    },
    "firmware": SOURCES["firmware"],
}


class Model:
    """Write the first sentence of each source, and cite it."""

    model_name = "fake-model"

    def __init__(self, covered: bool = True) -> None:
        self.covered = covered
        self.questions: list[str] = []
        self.checked: list[str] = []

    def answer(self, question, sources, on_block=None, conversation=""):
        self.questions.append(question)
        if not self.covered:
            return Reply((), covered=False)
        said = []
        for source in sources:
            text = source.text.split("\n\n")[1].strip()
            said.append(Passage(text, (source.id,), (Quote(source.id, text),)))
        block = Block("summary", passages=tuple(said))
        if on_block is not None:
            on_block(block)
        return Reply(tuple(said), covered=True, blocks=(block,))

    def step(self, question, sources, *_given, on_block=None, conversation="", **_rest):
        return self.answer(question, sources, on_block, conversation)

    def check(self, claims):
        self.checked += [claim.text for claim in claims]
        return Verdicts(tuple(STATED for _ in claims))


def at_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)


def write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


class WritesJson(Model):
    """Reply in the JSON of a backend, with no short answer and one section."""

    def answer(self, question, sources, on_block=None, conversation=""):
        self.questions.append(question)
        nothing = {"text": "", "source_ids": [], "quotes": []}
        said = []
        for source in sources:
            text = source.text.split("\n\n")[1].strip()
            part = re.search(r"front page of (`.+?`)", source.title)
            assert part is not None
            said.append(
                {
                    "text": f"{part[1]}: {text}",
                    "source_ids": [source.id],
                    "quotes": [{"source_id": source.id, "text": text}],
                }
            )
        section = {"heading": "", "style": "prose", "columns": [], "rows": []}
        reply = json.dumps(
            {
                "covered": True,
                "summary": nothing,
                "sections": [section | {"passages": said}],
                "gaps": [],
                "terms": [],
            }
        )
        if on_block is not None:
            _grounded.BlockStream(on_block).feed(reply)
        return _grounded.parse(reply, self.model_name)


@pytest.fixture()
def files() -> dict[str, dict[str, str]]:
    """Return the files of each source of the server."""
    return SOURCES


@pytest.fixture()
def server(
    files: dict[str, dict[str, str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Served]:
    """Return a server of three sources, which this machine reads over HTTP."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(bootstrap, "build_embedder", lambda s: FakeEmbedder())
    held = {
        f"https://svn.example.invalid/{name}": FakeSource(
            {path: text.encode() for path, text in texts.items()}
        )
        for name, texts in files.items()
    }
    monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: held[url])
    settings = of_the_user(
        Settings(
            git=False,
            about="What the team knows of the board.",
            sources=tuple(
                f"{name}=svn+https://svn.example.invalid/{name}=7" for name in SOURCES
            ),
            source_about=(
                "ish-wiki=The pages of the team.",
                "docs=The specifications of the board.",
                "firmware=The code that runs on the board.",
            ),
        )
    )
    tree = write(tmp_path / "tree", {"team.md": "# Team\n\nFour people.\n"})
    bootstrap.refresh_indexes(settings, tree, create=True)
    tools = server_module.IshTools(settings, tree, over_http=True)
    running = Running(tools.tools())
    served = Served(running)
    monkeypatch.setenv(MCP_TOKEN_ENV_VAR, TOKEN)
    monkeypatch.setenv(REMOTE_ENV_VAR, served.url)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(empty)
    yield served
    running.close()
    tools.close()


def use(monkeypatch: pytest.MonkeyPatch, model: Model) -> Model:
    monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
    return model


OPENING = """\
❯ What does this tree do?

What the team knows of the board.

 Part         What it holds                     Chunks
 ─────────────────────────────────────────────────────
 ish-wiki     The pages of the team.            2
 docs         The specifications of the board.  3
 firmware     The code that runs on the board.  3
 other files                                    1
"""


class TestAServerOfThreeSources:
    """One README stood for the whole server, and the rest was not named."""

    def test_a_terminal_shows_each_part_and_what_it_is_for(
        self, server: Served, monkeypatch, capsys
    ) -> None:
        model = use(monkeypatch, Model())
        at_a_terminal(monkeypatch)
        assert remote.main(["ask", QUESTION, *AS_A_TERMINAL]) == 0
        assert capsys.readouterr().out.rstrip() == (
            f"{OPENING}\n"
            "Short answer: The wiki explains how the team works. [1] The docs "
            "specify each\nblock of the board. [2] The firmware runs on the "
            "board. [3]\n\n"
            "Sources · 3 cited from 3 files: 3 doc "
            "──────────────────────────────────────────\n"
            "[1] ish-wiki/Home.md:1  Wiki"
            "                                                 doc\n"
            "[2] docs/README.md:1  Docs"
            "                                                   doc\n"
            "[3] firmware/README.md:1  Firmware"
            "                                           doc"
        )
        assert "svn.example.invalid" not in model.questions[0]

    def test_a_model_that_finds_nothing_leaves_the_table(
        self, server: Served, monkeypatch, capsys
    ) -> None:
        use(monkeypatch, Model(covered=False))
        at_a_terminal(monkeypatch)
        assert remote.main(["ask", QUESTION, *AS_A_TERMINAL]) == 0
        assert capsys.readouterr().out.rstrip() == OPENING.rstrip()

    def test_a_pipe_gets_a_table_of_markdown(
        self, server: Served, monkeypatch, capsys
    ) -> None:
        use(monkeypatch, Model())
        assert remote.main(["ask", QUESTION]) == 0
        out = capsys.readouterr().out
        assert "\n| `docs`      | The specifications of the board. | 3      |\n" in out
        assert out.index("| `docs`") < out.index("**Short answer:**")

    def test_the_server_answers_with_the_tools_it_has(
        self, server: Served, monkeypatch, capsys
    ) -> None:
        """One request says what it holds, and one gives every front page."""
        use(monkeypatch, Model())
        assert remote.main(["ask", QUESTION, "--brief"]) == 0
        assert [name for name, _arguments in server.calls] == ["about", "sources"]


@pytest.mark.parametrize("files", [ONE_PAGE])
class TestAServerWhereOneSourceHasAFrontPage:
    """A model searched for the other parts, and took a page for what a part is for."""

    def test_a_terminal_describes_that_part_alone(
        self, server: Served, monkeypatch, capsys
    ) -> None:
        model = use(monkeypatch, WritesJson())
        at_a_terminal(monkeypatch)
        assert remote.main(["ask", QUESTION, *AS_A_TERMINAL]) == 0
        assert capsys.readouterr().out.rstrip() == (
            "❯ What does this tree do?\n\n"
            "What the team knows of the board.\n\n"
            " Part         What it holds                     Chunks\n"
            " ─────────────────────────────────────────────────────\n"
            " ish-wiki     The pages of the team.            1\n"
            " docs         The specifications of the board.  2\n"
            " firmware     The code that runs on the board.  3\n"
            " other files                                    1\n\n"
            "firmware: The firmware runs on the board. [1]\n\n"
            "Sources · 1 cited from 1 file: 1 doc "
            "───────────────────────────────────────────\n"
            "[1] firmware/README.md:1  Firmware"
            "                                           doc"
        )
        [question] = model.questions
        assert "front page of these parts: `firmware`." in question
        assert [name for name, _arguments in server.calls] == ["about", "sources"]

    def test_each_plain_form_has_no_short_answer(
        self, server: Served, monkeypatch, capsys
    ) -> None:
        use(monkeypatch, WritesJson())
        assert remote.main(["ask", QUESTION]) == 0
        out = capsys.readouterr().out
        assert "\n\n`firmware`: The firmware runs on the board. [^1]\n" in out
        assert "Short answer" not in out
        assert remote.main(["ask", QUESTION, "--brief"]) == 0
        out = capsys.readouterr().out
        assert out.endswith("\n\n`firmware`: The firmware runs on the board.\n")

    def test_the_check_of_the_claims_keeps_it(
        self, server: Served, monkeypatch, capsys
    ) -> None:
        model = use(monkeypatch, WritesJson())
        monkeypatch.setenv("ISH_CHECK_CLAIMS", "true")
        assert remote.main(["ask", QUESTION]) == 0
        out = capsys.readouterr().out
        assert model.checked == ["`firmware`: The firmware runs on the board."]
        assert "`firmware`: The firmware runs on the board. [^1]\n" in out
        assert "Unconfirmed" not in out

    def test_a_config_that_allows_searches_changes_no_step(
        self, server: Served, monkeypatch, capsys
    ) -> None:
        """Three follow-up searches took 12.5 s, for the parts with no page."""
        model = use(monkeypatch, WritesJson())
        monkeypatch.setenv("ISH_ASK_TURNS", "3")
        monkeypatch.setenv("ISH_CHALLENGE", "true")
        assert remote.main(["ask", QUESTION]) == 0
        assert "The firmware runs on the board." in capsys.readouterr().out
        assert len(model.questions) == 1
        assert [name for name, _arguments in server.calls] == ["about", "sources"]


def test_a_repository_with_no_source_shows_its_folders(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = write(
        tmp_path / "board",
        {
            "README.md": "# Board tools\n\nThe tools build the board.\n",
            "src/a.py": "def one():\n    pass\n\n\ndef two():\n    pass\n",
            "docs/guide.md": "# Guide\n\nPress the button.\n",
            "tests/test_a.py": "def test_one():\n    pass\n",
        },
    )
    monkeypatch.setattr(bootstrap, "build_embedder", lambda s: FakeEmbedder())
    monkeypatch.chdir(root)
    use(monkeypatch, Model())
    at_a_terminal(monkeypatch)
    assert main(["ask", QUESTION, *FLAGS, *AS_A_TERMINAL]) == 0
    out = capsys.readouterr().out
    assert out.startswith(
        "❯ What does this tree do?\n\n"
        " Part         Chunks\n"
        " ───────────────────\n"
        " src/         2\n"
        " docs/        1\n"
        " tests/       1\n"
        " other files  1\n\n"
        "Short answer: The tools build the board. [1]\n\n"
        "Sources · 1 cited from 1 file: 1 doc "
    )
    assert "\n[1] README.md:1  Board tools" in out
