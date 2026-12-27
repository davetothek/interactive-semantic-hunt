"""Embedder protocol definition.

Satisfied by adapters that convert text into dense vector embeddings.

Documents and queries are separate methods because retrieval models are
often trained with a different task prefix for each. An adapter that has
no such convention may treat them identically.
"""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable


class EmbedderFailed(RuntimeError):
    """Raise when the backend cannot embed, with a text for a person.

    A log shows that text, so name an address through ``shown_url()``.
    """


class ModelUnavailable(EmbedderFailed):
    """Raise when the backend runs and does not have the model that it is given.

    The name can come from the config file of one tree. So a refresh of
    several trees leaves out that tree alone.
    """


@runtime_checkable
class Embedder(Protocol):
    """Contract for generating text embeddings."""

    model_name: str
    """Name of the model producing the vectors.

    Key stored vectors by it, so changing the model never mixes vectors
    that mean different things.
    """

    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """Convert stored texts into vectors.

        The returned sequence must have the exact same length as *texts*.
        The vector at index `i` corresponds to the text at `texts[i]`.
        """
        ...

    def embed_query(self, text: str) -> Sequence[float]:
        """Convert one search query into a vector.

        Return an empty sequence when the backend produces no vector.
        """
        ...
