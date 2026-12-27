"""An embedder of the registry that needs no model."""

from collections.abc import Sequence


class StubEmbedder:
    """Embed by length."""

    model_name = "stub"

    @classmethod
    def from_option(
        cls, model: str, context_tokens=None, pull=False, runtime=None
    ) -> "StubEmbedder":
        return cls()

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [[float(len(text)), 1.0] for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [float(len(text)), 1.0]
