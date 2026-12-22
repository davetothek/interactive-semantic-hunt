"""Test removing a stored index from the command line."""

import shutil
from pathlib import Path

import pytest

from ish.adapters.vector_store.sqlite import SqliteVectorStore
from ish.application.ranking import rank
from ish.interfaces.cli.main import main


@pytest.fixture()
def indexed(tmp_path: Path, monkeypatch) -> Path:
    """A tree with a stored index, in an index directory of its own."""
    tree = tmp_path / "proj"
    tree.mkdir()
    indexes = tmp_path / "idx"
    SqliteVectorStore(
        indexes / "proj.db", model_id="m", root=tree.resolve(), ranker=rank
    ).close()
    monkeypatch.setenv("ISH_CACHE_DIR", str(indexes))
    return tree


class TestForget:
    def test_the_index_is_removed(self, indexed: Path, tmp_path: Path, capsys) -> None:
        assert main(["--forget", str(indexed)]) == 0
        assert list((tmp_path / "idx").glob("*.db")) == []
        assert "Removed the index" in capsys.readouterr().err

    def test_a_gone_tree_can_still_be_forgotten(
        self, indexed: Path, tmp_path: Path
    ) -> None:
        shutil.rmtree(indexed)
        assert main(["--forget", str(indexed)]) == 0
        assert list((tmp_path / "idx").glob("*.db")) == []

    def test_each_tree_under_the_path_is_named(
        self, indexed: Path, tmp_path: Path, capsys
    ) -> None:
        below = indexed / "sub"
        below.mkdir()
        SqliteVectorStore(
            tmp_path / "idx" / "sub.db", model_id="m", root=below.resolve(), ranker=rank
        ).close()
        assert main(["--forget", str(indexed)]) == 0
        assert list((tmp_path / "idx").glob("*.db")) == []
        said = [line.split(":")[0] for line in capsys.readouterr().err.splitlines()]
        assert said == [
            f"Removed the index of {indexed.resolve()}",
            f"Removed the index of {below.resolve()}",
        ]

    def test_a_tree_without_an_index_is_an_error(
        self, indexed: Path, tmp_path: Path, caplog
    ) -> None:
        other = tmp_path / "other"
        other.mkdir()
        assert main(["--forget", str(other)]) == 1
        assert "No stored index" in caplog.text
        assert list((tmp_path / "idx").glob("*.db")) == [tmp_path / "idx" / "proj.db"]


class TestATreeForgetsNothing:
    """A config file of a tree that removes its index would act on a listing."""

    @pytest.mark.parametrize("option", ["forget", "sweep"])
    def test_the_index_stays(
        self, indexed: Path, tmp_path: Path, caplog, option: str
    ) -> None:
        (indexed / "ish.toml").write_text(f"{option} = true\n")
        (indexed / "app.py").write_text("def start():\n    pass\n")
        assert main(["list", str(indexed)]) == 0
        assert list((tmp_path / "idx").glob("*.db")) == [tmp_path / "idx" / "proj.db"]
        assert f"Ignore {option} in {indexed / 'ish.toml'}." in caplog.text


class TestSweep:
    def test_the_orphans_go_on_request(
        self, indexed: Path, tmp_path: Path, capsys, monkeypatch
    ) -> None:
        from ish import bootstrap

        class Backend:
            model_name = "stub"

            @classmethod
            def from_option(cls, model, context_tokens=None, pull=False, runtime=None):
                return cls()

            def embed_documents(self, texts):
                return [[1.0] for _ in texts]

            def embed_query(self, text):
                return [1.0]

        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", Backend)
        store = SqliteVectorStore(
            tmp_path / "idx" / "proj.db", model_id="m", ranker=rank
        )
        store.add_vectors({"orphan": [1.0]})
        store.close()
        assert main(["--sweep", str(indexed)]) == 0
        assert "Swept 1 vector" in capsys.readouterr().err

    def test_a_tree_without_an_index_is_an_error(
        self, indexed: Path, tmp_path: Path, caplog
    ) -> None:
        other = tmp_path / "other"
        other.mkdir()
        assert main(["--sweep", str(other)]) == 1
        assert "No stored index" in caplog.text
