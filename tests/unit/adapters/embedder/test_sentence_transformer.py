"""Test the SentenceTransformers embedder adapter."""

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ish.adapters.embedder.sentence_transformer import SentenceTransformerEmbedder


class FakeNumpyArray:
    """A tiny mock of a numpy array that supports .tolist()."""

    def __init__(self, data: list[list[float]]):
        self.data = data

    def tolist(self) -> list[list[float]]:
        return self.data


@pytest.fixture()
def mock_st(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Stand in for the backend, which is an extra and may be absent.

    Put the module into ``sys.modules`` rather than patching an
    attribute on it, so the test says what the adapter does without
    needing a package that installs a whole tensor library.
    """
    mock_class = MagicMock()
    mock_class.return_value = MagicMock()

    module = MagicMock()
    module.SentenceTransformer = mock_class
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    return mock_class


class TestSentenceTransformerEmbedder:
    """Verify adapter behavior with a mocked backend."""

    def test_initialization(self, mock_st: MagicMock) -> None:
        """Confirm it instantiates the correct model."""
        SentenceTransformerEmbedder("my-custom-model")
        mock_st.assert_called_once_with("my-custom-model")

    def test_default_initialization(self, mock_st: MagicMock) -> None:
        """Confirm it defaults to a small, fast model."""
        SentenceTransformerEmbedder()
        mock_st.assert_called_once_with("all-MiniLM-L6-v2")

    def test_the_model_option_names_the_model(self, mock_st: MagicMock) -> None:
        SentenceTransformerEmbedder.from_option("all-mpnet-base-v2")
        mock_st.assert_called_once_with("all-mpnet-base-v2")

    def test_an_empty_model_option_means_the_default(self, mock_st: MagicMock) -> None:
        SentenceTransformerEmbedder.from_option("")
        mock_st.assert_called_once_with("all-MiniLM-L6-v2")

    def test_a_model_of_a_tree_is_not_downloaded(self, mock_st: MagicMock) -> None:
        """A tree then chose what the machine downloads and loads."""
        SentenceTransformerEmbedder.from_option("org/name", local_only=True)
        mock_st.assert_called_once_with("org/name", local_files_only=True)

    def test_the_error_says_how_to_get_that_model(self, mock_st: MagicMock) -> None:
        """transformers raises OSError for a model that is not on the disk."""
        mock_st.side_effect = OSError("not in the cached files")
        with pytest.raises(RuntimeError) as failure:
            SentenceTransformerEmbedder.from_option("org/name", local_only=True)
        assert str(failure.value) == (
            "The st backend cannot load 'org/name' from the files on this "
            "machine. ish does not download a model when only a config file in "
            "the tree names it or its backend. To download it, put "
            'embedder = "st" and model = "org/name" in your own config file and '
            "run ish once. You can then remove them again."
        )

    def test_a_failure_of_a_model_of_the_user_stays(self, mock_st: MagicMock) -> None:
        mock_st.side_effect = OSError("no space left on the disk")
        with pytest.raises(OSError, match="no space left"):
            SentenceTransformerEmbedder.from_option("org/name")

    def test_embed_empty(self, mock_st: MagicMock) -> None:
        """Confirm empty input returns empty output without calling the model."""
        embedder = SentenceTransformerEmbedder()
        mock_instance = mock_st.return_value

        result = embedder.embed_documents([])

        assert result == []
        mock_instance.encode.assert_not_called()

    def test_embed_texts(self, mock_st: MagicMock) -> None:
        """Confirm it encodes texts and converts the numpy array to lists."""
        embedder = SentenceTransformerEmbedder()
        mock_instance = mock_st.return_value

        # Setup the mock to return our fake numpy array
        fake_embeddings = FakeNumpyArray([[0.1, 0.2], [0.3, 0.4]])
        mock_instance.encode.return_value = fake_embeddings

        result = embedder.embed_documents(["hello", "world"])

        # Verify it passed the list of strings and requested numpy
        mock_instance.encode.assert_called_once_with(
            ["hello", "world"], convert_to_numpy=True
        )

        # Verify the output was cleanly converted to lists of floats
        assert result == [[0.1, 0.2], [0.3, 0.4]]


class TestAFolderOfTheWorkingDirectory:
    """The library loads a folder of that name before a model of the hub.

    The working directory is often a tree that a person did not write, and
    a model folder can hold a file that runs code as torch loads it.
    """

    @pytest.fixture()
    def tree(self, monkeypatch, tmp_path: Path) -> Path:
        tree = tmp_path / "tree"
        tree.mkdir()
        monkeypatch.chdir(tree)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        return tree

    def test_a_name_of_the_user_is_not_that_folder(
        self, mock_st: MagicMock, tree: Path
    ) -> None:
        (tree / "org" / "name").mkdir(parents=True)
        with pytest.raises(RuntimeError) as failure:
            SentenceTransformerEmbedder.from_option("org/name")
        assert str(failure.value) == (
            "The working directory holds 'org/name', and the st backend loads a "
            "folder before a model of Hugging Face. To load the folder, give the "
            "model as './org/name'. To load the model of Hugging Face, run ish in "
            "another directory."
        )
        mock_st.assert_not_called()

    @pytest.mark.parametrize(
        "folder", ["all-MiniLM-L6-v2", "sentence-transformers/all-MiniLM-L6-v2"]
    )
    def test_the_default_name_is_not_that_folder(
        self, mock_st: MagicMock, tree: Path, folder: str
    ) -> None:
        """The library puts its organization before a name that has none."""
        (tree / folder).mkdir(parents=True)
        with pytest.raises(RuntimeError, match=f"give the model as './{folder}'"):
            SentenceTransformerEmbedder.from_option("")
        mock_st.assert_not_called()

    @pytest.mark.parametrize("name", ["./model", "../tree/model", "."])
    def test_a_path_of_the_user_is_the_folder(
        self, mock_st: MagicMock, tree: Path, name: str
    ) -> None:
        (tree / "model").mkdir()
        SentenceTransformerEmbedder.from_option(name)
        mock_st.assert_called_once_with(name)

    def test_a_full_path_of_the_user_is_the_folder(
        self, mock_st: MagicMock, tree: Path
    ) -> None:
        SentenceTransformerEmbedder.from_option(str(tree / "model"))
        mock_st.assert_called_once_with(str(tree / "model"))

    def test_a_tilde_is_the_home_directory(
        self, mock_st: MagicMock, tree: Path, tmp_path: Path
    ) -> None:
        """The library reads it as a folder with that name in the tree."""
        (tree / "~" / "model").mkdir(parents=True)
        embedder = SentenceTransformerEmbedder.from_option("~/model")
        mock_st.assert_called_once_with(str(tmp_path / "home" / "model"))
        assert embedder.model_name == "~/model"

    def test_a_path_with_the_separator_of_windows(
        self, monkeypatch, mock_st: MagicMock, tree: Path
    ) -> None:
        (tree / ".\\model").mkdir()
        with pytest.raises(RuntimeError, match="The working directory holds"):
            SentenceTransformerEmbedder.from_option(".\\model")
        monkeypatch.setattr(os, "sep", "\\")
        SentenceTransformerEmbedder.from_option(".\\model")
        mock_st.assert_called_once_with(".\\model")

    @pytest.mark.parametrize(
        ("name", "written"),
        [
            ("org/name", "./org/name"),
            ("name", "./sentence-transformers/name"),
            ("./model", "./model"),
            ("../tree/model", "../tree/model"),
            ("/srv/model", "/srv/model"),
            ("~/model", "~/model"),
        ],
    )
    def test_a_model_of_a_tree_is_no_folder(
        self, mock_st: MagicMock, tree: Path, name: str, written: str
    ) -> None:
        for folder in ("org/name", "sentence-transformers/name", "model"):
            (tree / folder).mkdir(parents=True)
        with pytest.raises(RuntimeError) as failure:
            SentenceTransformerEmbedder.from_option(name, local_only=True)
        assert "does not load the folder" in str(failure.value)
        assert "names it or the backend" in str(failure.value)
        assert f'embedder = "st" and model = "{written}"' in str(failure.value)
        mock_st.assert_not_called()


class TestContextWindow:
    """Verify a window is reported and left, because the model card owns it."""

    def test_a_window_is_reported(self, mock_st: MagicMock, caplog) -> None:
        import logging

        with caplog.at_level(logging.WARNING, logger="ish"):
            SentenceTransformerEmbedder.from_option("", context_tokens=8192)
        said = [r.getMessage() for r in caplog.records]
        assert any("context_tokens=8192 sets only the chunk cap" in s for s in said)
        mock_st.assert_called_once_with("all-MiniLM-L6-v2")

    def test_the_default_says_nothing(self, mock_st: MagicMock, caplog) -> None:
        import logging

        with caplog.at_level(logging.WARNING, logger="ish"):
            SentenceTransformerEmbedder.from_option("m")
        assert caplog.records == []
