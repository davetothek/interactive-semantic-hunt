"""Apply the task prefixes an embedding model was trained with.

Several retrieval models expect the caller to say whether a text is a
stored document or a search query, and they lose accuracy without it.
The convention belongs to the model, not to the backend serving it, so
both the llama.cpp and the Ollama adapter read the same table.

Measured on this repository with nomic-embed-text, 16 queries: the
prefixes moved top-1 accuracy from 62% to 75%.
"""

from collections import OrderedDict
from collections.abc import Sequence
from pathlib import Path

# Part of a model name -> (document prefix, query prefix).
# Match anywhere in the name, so a tag such as ":latest" and the path of a
# repository still hit.
_CONVENTIONS: dict[str, tuple[str, str]] = {
    "nomic-embed-text": ("search_document: ", "search_query: "),
    "nomic-ai/nomic-embed-text": ("search_document: ", "search_query: "),
    "mxbai-embed-large": (
        "",
        "Represent this sentence for searching relevant passages: ",
    ),
    "embeddinggemma": ("title: none | text: ", "task: search result | query: "),
}


# The models whose vectors carry LABELED in their stored name. An index can
# hold vectors that such a model made with no prefix, and a search must not
# compare the two.
_LABELED_APART = ("embeddinggemma",)
LABELED = "+task"


def stored_name(model_name: str) -> str:
    """Return the name that an index keeps the vectors of *model_name* under."""
    name = model_name.lower()
    apart = any(known in name for known in _LABELED_APART)
    return model_name + LABELED if apart else model_name


def prefixes_for(model_name: str) -> tuple[str, str]:
    """Return the (document, query) prefixes for *model_name*.

    Return empty strings for a model with no known convention, which
    leaves the text untouched.
    """
    name = model_name.lower()
    for known, pair in _CONVENTIONS.items():
        if known in name:
            return pair
    return ("", "")


# How many recent queries to keep. Typing walks over the same text as
# characters are added and removed, so a small cache turns a backspace
# from a request into a lookup.
QUERY_CACHE_SIZE = 128


class PrefixingEmbedder:
    """Add task prefixes, then hand the text to the concrete backend.

    A subclass names its model through this constructor and implements
    ``_embed``.
    """

    def __init__(self, model_name: str) -> None:
        self.model_name = model_name
        self._query_cache: OrderedDict[str, Sequence[float]] = OrderedDict()

    @classmethod
    def from_option(
        cls,
        model: str,
        context_tokens: int | None = None,
        *,
        pull: bool = False,
        runtime: Path | None = None,
        local_only: bool = False,
        host: str | None = None,
    ) -> "PrefixingEmbedder":
        """Build the backend the ``model`` option names. Empty means the default.

        *context_tokens* is the window the model reads of each text, or
        None to leave the backend's own default. With *pull*, a backend
        whose daemon serves the models gets a missing model from that
        daemon. A backend that gets its model by itself ignores *pull*.
        *runtime* is the directory where the processes of the user share
        files. A backend that embeds in its own process ignores it.
        With *local_only*, a backend that gets its model by itself
        downloads nothing, and raises ``RuntimeError`` for a model that is
        not on this machine. A backend with a daemon ignores it.
        *host* is the address of the daemon, or None for the default of the
        backend. A backend that embeds in its own process ignores it.
        Each backend reads the options its own way, so each defines this.
        """
        raise NotImplementedError

    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """Embed texts that will be stored and searched over."""
        if not texts:
            return []
        prefix, _ = prefixes_for(self.model_name)
        prepared = [f"{prefix}{text}" for text in texts] if prefix else list(texts)
        return self._embed(prepared)

    def embed_query(self, text: str) -> Sequence[float]:
        """Embed one search query, reusing a recent answer.

        An interactive search embeds a query on every keystroke, and
        deleting a character asks for text already seen.
        """
        cache = self._query_cache
        held = cache.get(text)
        if held is not None:
            cache.move_to_end(text)
            return held

        _, prefix = prefixes_for(self.model_name)
        vectors = self._embed_interactive([f"{prefix}{text}" if prefix else text])
        vector = vectors[0] if vectors else []

        cache[text] = vector
        if len(cache) > QUERY_CACHE_SIZE:
            cache.popitem(last=False)
        return vector

    def _embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """Encode already-prepared texts. Implemented by each adapter."""
        raise NotImplementedError

    def _embed_interactive(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """Encode text a person is waiting for.

        Take the same path as a stored text. A backend that can wait
        differently for a request somebody is watching overrides this.
        """
        return self._embed(texts)
