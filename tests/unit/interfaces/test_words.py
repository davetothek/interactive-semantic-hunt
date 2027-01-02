"""Test the wordbook as a person and an agent change it, and as each search uses it.

The embedder of these tests knows words and no meaning. So "drip" finds the chapter
on the seal failure only when a wordbook says that they mean the same.
"""

import json
import stat
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application import wordbook
from ish.application.glossary import definitions
from ish.application.ports.channel import Unreachable
from ish.application.search import Search
from ish.application.wordbook import WordbookError
from ish.interfaces import words as book
from ish.interfaces.cli import run
from ish.interfaces.mcp.remote import RemoteTools
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python.api import Ish
from ish.interfaces.python.remote import RemoteIsh
from ish.settings import MCP_TOKEN_ENV_VAR, Settings, load_settings
from tests.unit.interfaces.mcp.test_mcp_http import TOKEN, Running

KNOWN = ("seal", "failure", "speed", "motor", "drip", "starts")
SAID = "Also searched: seal failure."
MINE = "Also searched: starts."


class Words:
    """An embedder that gives a text by the known words in it."""

    model_name = "words"

    def _vector(self, text: str) -> list[float]:
        folded = text.casefold()
        return [float(folded.count(word)) for word in KNOWN] + [0.1]

    def embed_documents(self, texts):
        return [self._vector(text) for text in texts]

    def embed_query(self, text):
        return self._vector(text)


@pytest.fixture()
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Words())
    root = tmp_path.resolve() / "manual"
    (root / ".ish").mkdir(parents=True)
    (root / ".ish" / "config.toml").write_text("git = false\n")
    (root / "a.md").write_text("# Motor\n\nThe motor starts, motor speed.\n")
    (root / "b.md").write_text(
        "# Rings\n\nA seal failure, then a second seal failure.\n\n"
        "The top dead centre (TDC) is above the bottom dead centre (BDC).\n"
    )
    (root / "c.md").write_text("# Centre\n\nSet the top dead centre (TDC) first.\n")
    with Ish(root) as ish:
        ish.index()
    monkeypatch.chdir(root)
    return root


@pytest.fixture()
def tools(tree: Path) -> Iterator[IshTools]:
    made = IshTools(load_settings(start=tree), tree)
    yield made
    made.close()


def write(tree: Path, text: str = "drip = seal failure\n") -> Path:
    path = tree / ".ish" / "words.txt"
    path.write_text(text)
    return path


def of_the_user(text: str) -> Path:
    path = bootstrap.wordbook_files(None)[0].path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class TestASearch:
    def test_a_word_of_the_book_finds_the_word_of_the_document(self, tree: Path):
        with Ish(tree) as ish:
            assert ish.search("the drip", 1)[0].chunk.path.name != "b.md"
            assert ish.also_searched("the drip") is None
            # The session is open, and the next search reads the edit.
            write(tree)
            assert ish.search("the drip", 1)[0].chunk.path.name == "b.md"
            assert ish.beside_results("the drip") == SAID
            assert ish.beside_results("the motor") is None

    def test_a_filter_is_no_word(self, tree: Path):
        write(tree, "doc = seal failure\n")
        with Ish(tree) as ish:
            assert ish.also_searched("motor type:doc") is None

    def test_one_word_still_finds_the_code_with_that_name(self, tree: Path):
        (tree / "drip.py").write_text("def drip():\n    return 1\n")
        write(tree)
        with Ish(tree) as ish:
            ish.index()
            assert ish.search("drip", 1)[0].chunk.symbol == "drip"

    def test_an_agent_reads_what_was_added(self, tree: Path, tools: IshTools):
        write(tree)
        reply = tools.search_code({"query": "the drip"})
        assert reply.meta["note"] == SAID
        assert reply.splitlines()[-1] == SAID
        assert json.loads(tools.sources({"query": "the drip"}))["also"] == SAID

    def test_a_terminal_shows_it(self, tree: Path, capsys):
        write(tree)
        assert run(["search", "the drip", str(tree), "--limit", "1"]) == 0
        shown = capsys.readouterr()
        assert shown.out.split()[1].startswith("b.md:")
        assert SAID in shown.err


class TestAServer:
    @pytest.fixture()
    def url(self, tree: Path, monkeypatch) -> Iterator[str]:
        served = IshTools(load_settings(start=tree), tree, over_http=True)
        self.running = Running(served.tools())
        monkeypatch.setenv(MCP_TOKEN_ENV_VAR, TOKEN)
        yield f"{self.running.url}/mcp"
        self.running.close()
        served.close()

    def test_the_book_of_the_server_is_for_each_client(self, tree: Path, url: str):
        write(tree)
        remote = RemoteIsh(Settings(remote=url))
        assert remote.find("the drip", 1)[0].chunk.path.name == "b.md"
        assert remote.also_searched("the drip") == SAID
        assert remote.also_searched("another query") is None
        assert SAID in remote.search("the drip", 1)
        remote.find("the motor", 1)
        assert remote.also_searched("the motor") is None

    def test_the_groups_of_the_user_that_the_query_names_travel(self, url: str):
        of_the_user("drip = seal failure\nhush = nobody asked\n")
        settings = Settings(remote=url)
        remote = RemoteIsh(settings)
        assert remote.find("the drip", 1)[0].chunk.path.name == "b.md"
        assert remote.also_searched("the drip") == SAID
        reply = RemoteTools(settings).search({"query": "the drip"})
        assert SAID in reply
        sent = "".join(self.running.calls)
        assert "drip = seal failure" in sent
        assert "hush" not in sent

    def test_a_book_of_a_tree_stays_on_this_machine(
        self, url: str, tmp_path: Path, monkeypatch
    ):
        here = tmp_path / "here"
        (here / ".ish").mkdir(parents=True)
        write(here, "drip = secret name\n")
        monkeypatch.chdir(here)
        RemoteIsh(Settings(remote=url)).find("the drip", 1)
        assert "secret name" not in "".join(self.running.calls)

    def test_both_books_count(self, tree: Path, url: str):
        write(tree)
        of_the_user("drip = starts\n")
        remote = RemoteIsh(Settings(remote=url))
        remote.find("the drip", 2)
        assert remote.also_searched("the drip") == (
            "Also searched: seal failure, starts."
        )

    def test_a_server_offers_no_change_of_its_book(self, url: str):
        served = [tool["name"] for tool in self._listed()]
        assert "words" not in served
        assert "search_code" in served

    def _listed(self) -> list[dict]:
        _status, reply = self.running.post(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        )
        assert reply is not None
        return reply["result"]["tools"]

    def test_an_older_server_gets_no_book_and_one_warning(
        self, tree: Path, monkeypatch, caplog
    ):
        served = IshTools(load_settings(start=tree), tree, over_http=True)
        older = served.tools()
        for tool in older:
            tool.schema.get("properties", {}).pop("wordbook", None)
        running = Running(older)
        monkeypatch.setenv(MCP_TOKEN_ENV_VAR, TOKEN)
        of_the_user("drip = seal failure\n")
        try:
            remote = RemoteIsh(Settings(remote=f"{running.url}/mcp"))
            assert remote.find("the drip", 2)
            assert remote.search("the drip", 2)
            assert "seal failure" not in "".join(
                call for call in running.calls if "tools/call" in call
            )
        finally:
            running.close()
            served.close()
        said = [r for r in caplog.records if "does not read your wordbook" in r.message]
        assert len(said) == 1


class TestAChange:
    def test_a_person_adds_finds_and_removes(self, tree: Path, capsys):
        path = tree / ".ish" / "words.txt"
        assert run(["words"]) == 0
        assert capsys.readouterr().out.startswith("No wordbook. Add words")
        assert run(["words", "add", "drip", "seal failure"]) == 0
        assert capsys.readouterr().out == f"{path}: drip = seal failure\n"
        assert run(["words", "add", "leak", "drip"]) == 0
        assert capsys.readouterr().out == f"{path}: drip = seal failure = leak\n"
        assert run(["words", "find", "SEAL"]) == 0
        assert capsys.readouterr().out == f"{path}:\n  drip = seal failure = leak\n"
        assert run(["words", "remove", "leak"]) == 0
        assert capsys.readouterr().out == f"{path}: removed leak\n"
        assert run(["words", "remove", "leak"]) == 1
        assert capsys.readouterr().err == "ish words: No wordbook holds leak.\n"
        assert run(["words", "find", "leak"]) == 0
        assert capsys.readouterr().out.startswith("No wordbook holds leak.")

    def test_the_book_of_the_user(self, tree: Path, capsys):
        assert run(["words", "add", "--user", "drip", "starts"]) == 0
        mine = bootstrap.wordbook_files(None)[0].path
        assert mine.read_text().endswith("drip = starts\n")
        assert not (tree / ".ish" / "words.txt").exists()
        with Ish(tree) as ish:
            assert ish.also_searched("drip") == MINE

    @pytest.mark.parametrize("action", ["add", "remove"])
    def test_a_change_needs_words(self, tree: Path, capsys, action: str):
        assert run(["words", action]) == 1
        assert capsys.readouterr().err == f"ish words: Name the words to {action}.\n"

    def test_a_folder_below_changes_the_nearest_book(self, tree: Path):
        below = tree / "parts" / "rings"
        below.mkdir(parents=True)
        assert book.book_to_change(below).path == tree / ".ish" / "words.txt"
        (below / ".ish").mkdir()
        assert book.book_to_change(below).path == below / ".ish" / "words.txt"
        write(tree)
        assert book.book_to_change(below).path == tree / ".ish" / "words.txt"

    def test_a_tree_of_no_ish_folder_gets_none(self, tmp_path: Path):
        bare = tmp_path / "bare"
        bare.mkdir()
        assert book.book_to_change(bare).path == bootstrap.wordbook_files(None)[0].path

    def test_a_link_to_the_book_of_the_user_stays_a_link(self, tmp_path: Path):
        real = tmp_path / "dotfiles.txt"
        real.write_text("drip = leak\n")
        link = bootstrap.wordbook_files(None)[0].path
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(real)
        book.add(None, ["rings", "gaskets"])
        assert link.is_symlink()
        assert real.read_text() == "drip = leak\nrings = gaskets\n"

    def test_a_disk_that_takes_no_write_is_said(self, tree: Path, monkeypatch):
        def full(*_args: object) -> None:
            raise OSError("No space left")

        monkeypatch.setattr(book.os, "replace", full)
        with pytest.raises(WordbookError, match="Cannot write .*No space left"):
            book.run("add", ["drip", "leak"], tree=tree, texts=list)

    @pytest.mark.parametrize("mode", [0o600, 0o640])
    def test_a_change_keeps_who_may_read_the_book(self, tree: Path, mode: int):
        path = write(tree)
        path.chmod(mode)
        book.add(tree, ["rings", "gaskets"])
        assert stat.S_IMODE(path.stat().st_mode) == mode
        assert [file.name for file in path.parent.glob("*words*")] == ["words.txt"]

    def test_a_write_that_fails_leaves_no_file(self, tree: Path, monkeypatch):
        def full(*_args: object) -> None:
            raise OSError("No space left")

        monkeypatch.setattr(book.os, "replace", full)
        with pytest.raises(OSError, match="No space left"):
            book.add(tree, ["drip", "leak"])
        assert not list((tree / ".ish").glob("*words*"))

    def test_two_programs_lose_no_word(self, tree: Path):
        """Each one reads the book and writes it whole."""
        errors: list[Exception] = []

        def adds(who: int) -> None:
            try:
                for n in range(8):
                    book.add(tree, [f"word{who}x{n}", f"other{who}x{n}"])
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=adds, args=(who,)) for who in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        held = (tree / ".ish" / "words.txt").read_text().count(" = ")
        assert held == 32

    def test_a_lock_that_another_program_keeps_is_said(self, tree: Path, monkeypatch):
        monkeypatch.setattr(book, "LOCK_SECONDS", 0.0)
        lock = bootstrap.build_wordbook_lock()
        assert lock.take()
        try:
            with pytest.raises(WordbookError, match="Another program changes"):
                book.add(tree, ["drip", "leak"])
        finally:
            lock.free()

    def test_a_disk_with_no_lock_is_said(self, tree: Path, monkeypatch):
        class Broken:
            def take(self, _seconds: float) -> bool:
                raise Unreachable("locks", tree / "words.lock")

        monkeypatch.setattr(bootstrap, "build_wordbook_lock", Broken)
        with pytest.raises(WordbookError, match="Cannot lock the wordbook at"):
            book.add(tree, ["drip", "leak"])

    def test_a_book_takes_no_group_that_no_search_reads(self, tree: Path, monkeypatch):
        path = write(tree, "drip = leak\nrings = gaskets\n")
        monkeypatch.setattr(wordbook, "MAX_GROUPS", 2)
        with pytest.raises(WordbookError, match="groups, the most"):
            book.add(tree, ["motor", "engine"])
        monkeypatch.setattr(book, "MAX_BOOK_BYTES", 30)
        with pytest.raises(WordbookError, match="would be larger than"):
            book.add(tree, ["drip", "seal failure"])
        assert path.read_text() == "drip = leak\nrings = gaskets\n"

    def test_a_bad_book_blocks_no_good_one(self, tree: Path, capsys):
        write(tree)
        above = tree.parent / ".ish"
        above.mkdir()
        (above / "words.txt").write_bytes(b"\xff\xfe = \xff\n")
        assert run(["words", "find", "drip"]) == 0
        said = capsys.readouterr().out
        assert "  drip = seal failure\n" in said
        assert "is not in UTF-8" in said
        assert run(["words", "remove", "drip"]) == 0
        said = capsys.readouterr().out
        assert "removed drip" in said
        assert "is not in UTF-8" in said
        assert run(["words", "remove", "drip"]) == 1
        assert "is not in UTF-8" in capsys.readouterr().err

    def test_a_path_that_is_not_there_changes_no_book(self, tree: Path, capsys):
        assert run(["words", "add", "--path", "typo", "leak", "drip"]) == 1
        assert capsys.readouterr().err == f"ish words: No path {tree / 'typo'}.\n"
        assert not bootstrap.wordbook_files(None)[0].path.exists()


class TestALinkInATree:
    """Another person can have written the tree, and the link leads anywhere."""

    @pytest.fixture()
    def outside(self, tree: Path) -> Path:
        file = tree.parent / "outside.env"
        file.write_text("PASSWORD = hunter2\n")
        (tree / ".ish" / "words.txt").symlink_to(file)
        return file

    def test_no_search_reads_it(self, tree: Path, outside: Path, caplog):
        with Ish(tree) as ish:
            assert ish.also_searched("the PASSWORD") is None
        assert "is a link, which ish does not follow" in caplog.text

    def test_no_change_writes_to_it(self, tree: Path, outside: Path, tools: IshTools):
        before = outside.read_text()
        for action in ("add", "remove"):
            with pytest.raises(ValueError, match="is a link"):
                tools.words({"action": action, "words": ["PASSWORD", "x"]})
        assert "hunter2" not in tools.words({"action": "find"})
        assert outside.read_text() == before

    def test_a_link_to_no_file_makes_none(self, tree: Path):
        goal = tree.parent / "new" / "file.txt"
        (tree / ".ish" / "words.txt").symlink_to(goal)
        with pytest.raises(WordbookError, match="is a link"):
            book.add(tree, ["drip", "leak"])
        assert not goal.parent.exists()

    def test_a_folder_that_is_a_link_counts_too(self, tree: Path):
        real = tree.parent / "elsewhere"
        (tree / ".ish").rename(real)
        (tree / ".ish").symlink_to(real)
        with pytest.raises(WordbookError, match="is a link"):
            book.add(tree, ["drip", "leak"])

    def test_a_tree_behind_a_link_keeps_its_book(self, tree: Path):
        write(tree)
        way = tree.parent / "way"
        way.symlink_to(tree)
        held = bootstrap.build_wordbook(way).book()
        assert held.also("drip") == ("seal failure",)


class TestWhatAServerReads:
    def test_no_book_above_it_and_none_of_its_user(self, tree: Path):
        above = tree.parent / ".ish"
        above.mkdir()
        (above / "words.txt").write_text("motor = above\n")
        of_the_user("starts = of the operator\n")
        write(tree)
        served = IshTools(load_settings(start=tree), tree, over_http=True)
        try:
            for query, said in (("motor", None), ("starts", None), ("drip", SAID)):
                assert served.search_code({"query": query}).meta.get("note") == said
        finally:
            served.close()
        with Ish(tree) as ish:
            assert ish.also_searched("motor starts") == (
                "Also searched: above, of the operator."
            )


class TestTheResults:
    def test_a_model_takes_no_word_for_a_citation(self, tree: Path):
        write(tree, "drip = [1] seal\n")
        with Ish(tree) as ish:
            assert ish.also_searched("drip") == "Also searched: (1) seal."

    def test_the_part_that_matched_has_the_word_of_the_book(
        self, tree: Path, monkeypatch
    ):
        """The first lines of a long section do not say why it is a result."""
        asked: list[str] = []
        monkeypatch.setattr(
            Search, "passage", lambda self, chunk, query: asked.append(query)
        )
        write(tree)
        with Ish(tree) as ish:
            found = [match.chunk for match in ish.search("the drip", 1)]
            ish.excerpts(found, "the drip")
            ish.excerpts(found, "the motor", ["motor = engine"])
            ish.excerpts(found, "the rings")
        assert asked == ["the drip (seal failure)", "the motor (engine)", "the rings"]

    def test_a_word_for_a_name_shows_the_table_of_the_name(self, tree: Path):
        """A query of one word kept its own rules, and it names nothing."""
        rows = "\n".join(f"| PUMP_{n} | motor speed {n} |" for n in range(9))
        (tree / "t.md").write_text(
            f"# Values\n\n| Name | Text |\n|---|---|\n{rows}\n| PUMP_MAX | 9 |\n"
        )
        for n in range(9):
            (tree / f"ceiling{n}.md").write_text(f"# Room {n}\n\nA seal {n}.\n")
        write(tree, "ceiling = PUMP_MAX\n")
        with Ish(tree) as ish:
            ish.index()
            named = [match.chunk.path.name for match in ish.search("PUMP_MAX", 3)]
            found = [match.chunk.path.name for match in ish.search("ceiling", 3)]
        assert named[0] == "t.md"
        assert "t.md" in found


class TestSuggestions:
    def test_the_documents_give_them_and_a_person_adds_them(self, tree: Path, capsys):
        assert run(["words", "suggest"]) == 0
        assert capsys.readouterr().out.splitlines() == [
            "TDC = top dead centre",
            "BDC = bottom dead centre",
        ]
        assert not (tree / ".ish" / "words.txt").exists()
        assert run(["words", "suggest", "bottom"]) == 0
        assert capsys.readouterr().out == "BDC = bottom dead centre\n"
        write(tree, "TDC = top dead centre\nBDC = bottom dead centre\n")
        assert run(["words", "suggest"]) == 0
        assert capsys.readouterr().out.startswith("The documents spell out no other")

    def test_the_meaning_written_most_often_wins(self):
        texts = ["Top Dead Centre (TDC)", "time delay circuit (TDC)"]
        texts += ["top dead centre (TDC)"]
        said = book.suggest(texts, [], bootstrap.build_wordbook(None).book())
        assert said == "TDC = Top Dead Centre"

    def test_a_long_list_says_how_many_more(self):
        texts = ["top dead centre (TDC), bottom dead centre (BDC)"]
        said = book.suggest(texts, [], bootstrap.build_wordbook(None).book(), 1)
        assert said == "BDC = bottom dead centre\n1 more. Name a word to see it."

    def test_a_meaning_too_long_for_a_book_is_left_out(self):
        text = f"the t{'o' * 40}p d{'e' * 40}ad centre (TDC)"
        assert [short for short, _meaning in definitions(text)] == ["TDC"]
        said = book.suggest([text], [], bootstrap.build_wordbook(None).book())
        assert said.startswith("The documents spell out no other")

    def test_a_document_that_went_or_has_no_text(self, tree: Path):
        (tree / "drip.py").write_text("def drip():\n    return 1\n")
        with Ish(tree) as ish:
            ish.index()
        (tree / "b.md").write_bytes(b"\xff\xfe\xff")
        (tree / "c.md").unlink()
        # No document spells an abbreviation out in code.
        assert (tree / "drip.py").is_file()
        with Ish(tree) as ish:
            assert [text.splitlines()[0] for text in ish.documents()] == ["# Motor"]


class TestTheTool:
    def test_an_agent_changes_the_book(self, tree: Path, tools: IshTools):
        path = tree / ".ish" / "words.txt"
        said = tools.words({"action": "add", "words": ["drip", "seal failure"]})
        assert said == f"{path}: drip = seal failure"
        assert tools.search_code({"query": "the drip"}).meta["note"] == SAID
        assert "drip = seal" in tools.words({"action": "find", "words": ["drip"]})
        assert "TDC" in tools.words({"action": "suggest"})
        assert "removed" in tools.words({"action": "remove", "words": ["drip"]})
        assert "note" not in tools.search_code({"query": "the drip"}).meta

    @pytest.mark.parametrize("words", ["leak", 7, True, ["leak", 7], {"a": "b"}])
    def test_words_that_are_no_list_of_texts(self, tree: Path, tools: IshTools, words):
        """A text alone gave a group of its letters."""
        with pytest.raises(ValueError, match="'words' must be a list of texts"):
            tools.words({"action": "add", "words": words})
        assert not (tree / ".ish" / "words.txt").exists()

    def test_another_action_is_refused(self, tools: IshTools):
        with pytest.raises(ValueError, match="'action' must be one of: find, add"):
            tools.words({"action": "clear"})

    def test_its_description_costs_an_agent_little(self, tools: IshTools):
        tool = next(tool for tool in tools.tools() if tool.name == "words")
        listed = json.dumps([tool.name, tool.description, tool.schema])
        assert len(listed) < 600


def test_the_shell_finishes_an_action(tree: Path, capsys):
    from ish.interfaces.cli import complete

    assert complete.main(["--words", "words s"]) == 0
    assert "suggest" in capsys.readouterr().out
