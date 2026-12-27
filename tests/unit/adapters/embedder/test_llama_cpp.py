"""Test the llama.cpp embedder adapter."""

from unittest.mock import MagicMock

import pytest

from ish.adapters.embedder.llama_cpp import LlamaCppEmbedder


@pytest.fixture()
def mock_llama_cpp(monkeypatch: pytest.MonkeyPatch) -> tuple[MagicMock, MagicMock]:
    """Mock huggingface_hub and llama_cpp."""
    mock_hf = MagicMock()
    mock_hf.hf_hub_download.return_value = "/fake/path/model.gguf"

    mock_hf_utils = MagicMock()
    mock_hf_utils_logging = MagicMock()
    mock_hf.utils = mock_hf_utils
    mock_hf.utils.logging = mock_hf_utils_logging

    import sys

    monkeypatch.setitem(sys.modules, "huggingface_hub", mock_hf)
    monkeypatch.setitem(sys.modules, "huggingface_hub.utils", mock_hf_utils)
    monkeypatch.setitem(
        sys.modules, "huggingface_hub.utils.logging", mock_hf_utils_logging
    )

    mock_llama_module = MagicMock()
    mock_llama_class = MagicMock()
    mock_llama_module.Llama = mock_llama_class

    mock_instance = MagicMock()
    mock_llama_class.return_value = mock_instance

    monkeypatch.setitem(sys.modules, "llama_cpp", mock_llama_module)

    return mock_hf, mock_instance


class TestLlamaCppEmbedder:
    """Verify adapter behavior with mocked C++ backend."""

    def test_initialization(self, mock_llama_cpp: tuple[MagicMock, MagicMock]) -> None:
        """Confirm it downloads the model and initializes the engine."""
        mock_hf, mock_instance = mock_llama_cpp

        # This will trigger the downloads and instantiation
        LlamaCppEmbedder(repo_id="fake-repo", filename="fake.gguf")

        mock_hf.hf_hub_download.assert_called_once_with(
            repo_id="fake-repo", filename="fake.gguf"
        )

        # Verify Llama was instantiated with the downloaded path and embedding mode
        import llama_cpp

        llama_cpp.Llama.assert_called_once_with(
            model_path="/fake/path/model.gguf", embedding=True, verbose=False
        )

    def test_the_model_option_splits_repo_and_file(
        self, mock_llama_cpp: tuple[MagicMock, MagicMock]
    ) -> None:
        mock_hf, _ = mock_llama_cpp
        LlamaCppEmbedder.from_option("org/repo-GGUF/weights.gguf")
        mock_hf.hf_hub_download.assert_called_once_with(
            repo_id="org/repo-GGUF", filename="weights.gguf"
        )

    def test_an_empty_model_option_means_the_default(
        self, mock_llama_cpp: tuple[MagicMock, MagicMock]
    ) -> None:
        mock_hf, _ = mock_llama_cpp
        LlamaCppEmbedder.from_option("")
        mock_hf.hf_hub_download.assert_called_once_with(
            repo_id="nomic-ai/nomic-embed-text-v1.5-GGUF",
            filename="nomic-embed-text-v1.5.Q4_K_M.gguf",
        )

    def test_a_model_of_a_tree_is_not_downloaded(
        self, mock_llama_cpp: tuple[MagicMock, MagicMock]
    ) -> None:
        """A tree then chose what the machine downloads and loads."""
        mock_hf, _ = mock_llama_cpp
        LlamaCppEmbedder.from_option("org/repo/w.gguf", local_only=True)
        mock_hf.hf_hub_download.assert_called_once_with(
            repo_id="org/repo", filename="w.gguf", local_files_only=True
        )

    def test_the_error_says_how_to_get_that_model(
        self, mock_llama_cpp: tuple[MagicMock, MagicMock]
    ) -> None:
        """huggingface_hub raises a FileNotFoundError for an absent file."""
        mock_hf, _ = mock_llama_cpp
        mock_hf.hf_hub_download.side_effect = FileNotFoundError("not cached")
        with pytest.raises(RuntimeError) as failure:
            LlamaCppEmbedder.from_option("org/repo/a b.gguf", local_only=True)
        assert str(failure.value) == (
            "The llama.cpp backend cannot load 'org/repo/a b.gguf' from the "
            "files on this machine. ish does not download a model when only a "
            "config file in the tree names it or its backend. To download it, "
            'put embedder = "llama.cpp" and model = "org/repo/a b.gguf" in your '
            "own config file and run ish once. You can then remove them again."
        )

    @pytest.mark.parametrize("name", ["x.gguf", "a/b/c/x.gguf"])
    def test_a_name_that_is_no_repository_gives_that_error_too(
        self, mock_llama_cpp: tuple[MagicMock, MagicMock], name: str
    ) -> None:
        """huggingface_hub raises an HFValidationError, which is a ValueError."""
        mock_hf, _ = mock_llama_cpp
        mock_hf.hf_hub_download.side_effect = ValueError("Repo id must be ...")
        with pytest.raises(RuntimeError) as failure:
            LlamaCppEmbedder.from_option(name, local_only=True)
        assert f"backend cannot load '{name}' from" in str(failure.value)
        assert f'model = "{name}"' in str(failure.value)

    def test_a_failure_of_a_model_of_the_user_stays(
        self, mock_llama_cpp: tuple[MagicMock, MagicMock]
    ) -> None:
        mock_hf, _ = mock_llama_cpp
        mock_hf.hf_hub_download.side_effect = OSError("no space left on the disk")
        with pytest.raises(OSError, match="no space left"):
            LlamaCppEmbedder.from_option("org/repo/w.gguf")

    def test_embed_empty(self, mock_llama_cpp: tuple[MagicMock, MagicMock]) -> None:
        """Confirm empty input returns empty output without calling the engine."""
        _, mock_instance = mock_llama_cpp
        embedder = LlamaCppEmbedder()

        result = embedder.embed_documents([])

        assert result == []
        mock_instance.create_embedding.assert_not_called()

    def test_embed_texts(self, mock_llama_cpp: tuple[MagicMock, MagicMock]) -> None:
        """Confirm it extracts the embeddings from the OpenAI-style response payload."""
        _, mock_instance = mock_llama_cpp
        embedder = LlamaCppEmbedder()

        # Mock an OpenAI-style embeddings response
        mock_instance.create_embedding.return_value = {
            "object": "list",
            "data": [
                {"object": "embedding", "embedding": [0.1, 0.2], "index": 0},
                {"object": "embedding", "embedding": [0.8, 0.9], "index": 1},
            ],
            "model": "/fake/path/model.gguf",
            "usage": {"prompt_tokens": 12, "total_tokens": 12},
        }

        result = embedder.embed_documents(["hello", "world"])

        mock_instance.create_embedding.assert_called_once_with(
            ["search_document: hello", "search_document: world"]
        )
        assert result == [[0.1, 0.2], [0.8, 0.9]]


class TestContextWindow:
    """Verify the window is set when the model loads, and only when asked."""

    def test_a_window_becomes_n_ctx(
        self, mock_llama_cpp: tuple[MagicMock, MagicMock]
    ) -> None:
        import llama_cpp

        LlamaCppEmbedder.from_option("org/repo/w.gguf", context_tokens=8192)
        llama_cpp.Llama.assert_called_once_with(
            model_path="/fake/path/model.gguf",
            embedding=True,
            verbose=False,
            n_ctx=8192,
        )

    def test_the_default_leaves_the_engine_to_its_own(
        self, mock_llama_cpp: tuple[MagicMock, MagicMock]
    ) -> None:
        import llama_cpp

        LlamaCppEmbedder.from_option("", context_tokens=8192)
        assert llama_cpp.Llama.call_args.kwargs["n_ctx"] == 8192
        llama_cpp.Llama.reset_mock()
        LlamaCppEmbedder.from_option("")
        assert "n_ctx" not in llama_cpp.Llama.call_args.kwargs
